# COD budget memo

For media buyers who run Meta ads for brands that sell cash on delivery (COD). Meta counts a COD order as a sale even when it comes back, so its ROAS looks too high. This tool works out ROAS on delivered orders, counts the orders still in transit at a worst case, and splits the budget you have left:

> **Move ₹42,000 to B: Night cream lookalike now.**
> ₹18,000 waits until 4 November 2026. Check again then with fresh files.

It runs on your computer and reads files you export. It never connects to an ad account, and you make the change yourself.

## Start

You need Python 3.11 or newer.

```bash
python3 -m venv .venv && .venv/bin/pip install -r code/requirements.txt
.venv/bin/python code/app.py
```

Open the address it prints and press **Try the COD sample**, then **Make the memo**. No API key is needed. Click any figure to see the uploaded rows behind it. The sample brand and its orders are invented.

## Use your own files

| File | What it needs |
|---|---|
| Meta Ads Manager export | One row per ad set: name, amount spent, results and reporting dates. Add the ad set ID if you can. |
| Orders export | Order number, date and total, plus the ad set. Shopify's export works if your UTM tags are saved on the order. |
| Courier file | Order number, delivery status and status date. Needed with Shopify, whose export doesn't say what was delivered. |
| Leads file | For lead generation, in place of orders. |

All files are CSV, in INR or USD. If a column has another name, the tool asks you to choose it.

**Orders must say which ad set they came from.** The tool looks for an ad set column you choose, then for `utm_content`, `utm_term`, `utm_campaign` or the ad set ID in Shopify's `Note Attributes` and `Tags`. It matches on ID, then on the exact name, and never guesses. An ad set with too few matched orders waits. If nothing matches, the memo gives an account-wide estimate, moves no money and shows how to set up the tags.

**The client's rules.** Paste their message. With a Groq, Gemini or NVIDIA key in `.env` (see `.env.example`), a model fills in the form, and code drops any rule whose quote or number isn't in the message. Without a key, you fill in the same form. You check the rules either way. Only the message and the ad set names are sent.

**Next week,** upload the record you downloaded under *Check an old memo*, with the same orders exported again, to see how they turned out.

## How it decides

1. Orders are delivered, lost (returned, cancelled or refunded) or in transit, as they stood on the snapshot date.
2. The estimate assumes orders in transit are lost at the same rate as the settled ones. The worst case uses the 90% upper bound of that rate.
3. If your file shows that losses take over a day longer to settle than good orders, on average, the worst case also looks at only the orders old enough for a loss to have shown up. It uses their rate if it's worse.
4. An ad set gets money only if its worst case meets the client's limit. With fewer than 20 settled orders it gets a small test. Together, tests take at most 10% of the budget.
5. If even the best case misses the limit, the advice is not to add money. Anything else waits, with a date to check again.

These numbers are judgement calls, printed on every memo. They live in `code/memo/config.py`.

## How well it works

There are no results from real accounts yet. These are 200 invented cases the tool had never been run on when its rules were committed. Each case's orders have a known ending, and ad sets sit close to the client's limit, so these are hard cases.

| Method | Money that went to ad sets that finally missed the limit | Share of the good money it found | Broke a client rule |
|---|---|---|---|
| This tool | 14% | 59% | 0 of 200 |
| This tool without the slow-returns rule (step 3) | 19% | 65% | 0 of 200 |
| Trusting Meta's numbers | 37% | 89% | 0 of 200 |
| Counting settled orders only | 0% | under 1% | 0 of 200 |

**Slow returns are the main risk.** When returns take longer to show up than deliveries, the orders that have settled are mostly good news. An earlier set of 40 cases exposed this: 25% of the money moved went to ad sets that finally missed, so step 3 was added. It helps but doesn't remove the problem. Treat "move now" as "passes on today's evidence", not as a guarantee.

**Against asking a model directly.** Gemini 3.5 Flash-Lite got the same files and the client's note in one prompt, for the first 40 of those cases:

| Method | Money that went to ad sets that finally missed the limit | Share of the good money it found | Broke a client rule |
|---|---|---|---|
| This tool | 17% | 47% | 0 of 40 |
| Gemini 3.5 Flash-Lite, one prompt | 51% | 69% | 7 of 40 |

That is a small, fast model. A larger one, NVIDIA's Nemotron 3.5 Super, gave a usable answer on only 19 of the 40. On those 19 it sent 29% to ad sets that finally missed, against 4% for this tool, and found 54% of the good money against 30%. No top-tier model has been compared.

The tool is given each case's rules, while the models read them from the note, so its score leaves out mistakes in reading notes. To repeat the comparison with a key in `.env`, run `memo_score.py --model`.

## Limits

- It shows which ad set orders are recorded against. It doesn't prove the ads caused them.
- It assumes the next rupee performs like the last one.
- Reading a client's note with a live model has only been tried on seven short invented notes. Check the rules it fills in.
- Files are held in memory for an hour. Names, phones, emails and addresses are dropped as a file is read.

## Checks

```bash
.venv/bin/pip install pytest
.venv/bin/python -m pytest code/tests
.venv/bin/python code/evaluation/memo_check.py    # a second implementation, compared on 200 cases
.venv/bin/python code/evaluation/memo_score.py    # the table above
```

`memo_check.py` works from the raw files, shares no code with `code/memo/`, and gets its statistics another way.

## The older engine

`code/main.py` is the project this grew from. It answers written ad-budget requests from SQLite tables in US dollars, and uses models to read rules, inspect artwork and explain the plan. The memo reuses its exact arithmetic, its rule that every quote must be in the source, and its model client. Run it with `.venv/bin/python code/main.py`, then check it with `code/evaluation/main.py --output output.csv --traces traces`. Its table layout is at the top of `code/make_sample_data.py`.
