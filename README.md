# Campaign budget agent

Checks whether the evidence justifies moving ad money, and holds the money when it doesn't.

Give it a client's question, the remaining budget and the campaign records. It returns which ads to fund, where and how much, with the records behind each number and a short explanation.

## How it works

| Step | Who does it | What happens |
| --- | --- | --- |
| Interpret | Model | Turns the question and limit notes into a fixed form. Code rejects any rule whose quote or number isn't in the source. |
| Retrieve | Code | Loads only records dated on or before the decision date. A later pending report replaces an earlier settled one. |
| Inspect | Vision model | If a placement has an artwork rule, looks at the images, or the video frames that played, and gives a verdict for each ad. |
| Bound | Model, then code | When a rate is still open, works out the best and worst case. The ad is funded only if the client accepts a worst case inside the limit. |
| Solve | Code | Applies eligibility, limits, caps, whole blocks and fixed packages with exact fractions. |
| Write | Model | Explains the plan and drafts test findings, one new test and one creative edit when asked. |
| Verify | Code | Rejects unknown IDs, figures that aren't in the records and invented tests. |
| Review | Second model | Lists statements the records contradict. The writer gets one rewrite. |

Models handle language and images. Code handles dates, arithmetic and money, and enforces the budget and caps whatever a model says. Text inside ads and notes is treated as data, not instructions.

## Set up

You need Python 3.11 or newer. Video ads also need `ffmpeg`.

```bash
python3 -m venv .venv
.venv/bin/pip install -r code/requirements.txt pytest
cp .env.example .env
```

Add a Gemini key to `.env`. Groq, NVIDIA and Mistral keys are optional. For Amazon Bedrock, set `MODEL_ORDER=bedrock` and sign in with the AWS CLI.

## Run

```bash
.venv/bin/python code/main.py                     # writes output.csv and traces/
.venv/bin/python code/main.py --cases case_01     # only some requests
.venv/bin/python code/evaluation/main.py --output output.csv --traces traces
```

## Sample data

`dataset/` holds 12 requests for three invented brands. `code/make_sample_data.py` writes all of it, including the pictures. The requests include cheap ads that break the client's limit, rates that are still open, a placement the client can't use, and reports that arrive after the decision date.

To use your own records, write the same tables and pass `--dataset`. The column names are at the top of `code/make_sample_data.py`. There is no importer for Google Ads or Meta Ads exports yet.

## Checks

```bash
.venv/bin/python -m pytest code/tests
.venv/bin/python code/evaluation/selftest.py      # plants errors and traps, and checks they are caught
```

The evaluator recomputes every plan from the raw tables and shares no code with the solver. It marks a request REVIEW when the tables alone can't settle it, such as a rule about artwork. REVIEW isn't a pass.

## Limits

- The sample data is small and made up. It shows the rules work, not how accurate the agent is on real campaigns.
- Artwork verdicts come from a vision model and are the least certain part.
- Model wording can change between runs. Budgets and caps are always enforced by code.
- The agent recommends. It doesn't buy ads.
