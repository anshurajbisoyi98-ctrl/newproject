"""Write usage_report.md from the traces of the run that produced output.csv."""
import argparse
import json
from collections import defaultdict
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from agent.llm import PRICES  # noqa: E402


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--traces", type=Path, default=HERE.parents[1] / "traces")
    p.add_argument("--report", type=Path, default=HERE / "usage_report.md")
    args = p.parse_args()
    files = sorted(args.traces.glob("case_*.json"))
    models, stages = defaultdict(lambda: [0, 0.0, 0, 0, 0.0]), defaultdict(lambda: [0, 0.0, 0, 0])

    def add(call, stage):
        # An answer that shared a request with others counts as that fraction of a model call.
        part = 1 / call.get("batch_size", 1)
        price = PRICES.get(call["model"])
        fresh, _, out = price or (0, 0, 0)
        cost = (call["input_tokens"] * fresh + call["output_tokens"] * out) / 1e6
        m = models[(call["provider"], call["model"], price is not None)]
        for i, v in enumerate((1, part, call["input_tokens"], call["output_tokens"], cost)):
            m[i] += v
        s = stages[stage]
        for i, v in enumerate((1, part, call["input_tokens"], call["output_tokens"])):
            s[i] += v

    for f in files:
        for step in json.loads(f.read_text(encoding="utf-8"))["trace"]["steps"]:
            for call in step.get("calls", []):
                add(call, step["step"])
    shared = args.traces / "shared-calls.json"
    if shared.exists():
        for call in json.loads(shared.read_text(encoding="utf-8")):
            add(call, "shared: " + call["stage"])
    n = len(files) or 1
    total = [sum(m[i] for m in models.values()) for i in range(5)]
    tokens = total[2] + total[3]
    lines = ["# Token usage and cost", "",
             f"Written by `code/evaluation/usage.py` from the traces of one run over {len(files)} requests.",
             "Several independent cases share one model request, so answers outnumber calls.", "",
             "| Provider | Model | Answers | Model calls | Input tokens | Output tokens | Cost at list price |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for (provider, model, priced), m in sorted(models.items()):
        lines.append(f"| {provider} | {model} | {m[0]} | {m[1]:.0f} | {m[2]:,} | {m[3]:,} | "
                     + (f"${m[4]:.3f} |" if priced else "price not recorded |"))
    lines.append(f"| **Total** | | {total[0]} | {total[1]:.0f} | {total[2]:,} | {total[3]:,} | ${total[4]:.3f} |")
    lines += ["", f"- Total tokens: {tokens:,}. Average per request: {tokens / n:,.0f}.",
              f"- Estimated cost at list price: ${total[4]:.3f} in total, ${total[4] / n:.5f} per request,"
              " for models with a recorded price.",
              "- Amount billed: $0 where the provider's free tier was used.",
              "- Token counts come from each provider's usage field. A shared request is split evenly between"
              " its cases. Output tokens include thinking tokens.", "",
              "| Step | Answers | Model calls | Input tokens | Output tokens |", "| --- | --- | --- | --- | --- |"]
    lines += [f"| {k} | {s[0]} | {s[1]:.0f} | {s[2]:,} | {s[3]:,} |" for k, s in sorted(stages.items())]
    args.report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {args.report}: {tokens:,} tokens over {len(files)} requests")


if __name__ == "__main__":
    main()
