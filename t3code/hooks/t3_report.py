"""Report T3 jobs using only provider-reported usage."""
import json


def summary(events, as_json, steps):
    jobs = [e for e in events if e.get("type") == "t3_child"]
    if as_json:
        print(json.dumps({"steps": steps, "children": jobs,
                          "limit_hits": [e for e in events if e.get("type") == "limit_hit"],
                          "tokens_source": "reported T3 usage only"}))
    else:
        print("| Job | Provider | Model | Status | Seconds | Input | Output |")
        print("|---|---|---|---|---|---|---|")
        for job in jobs:
            route = job["target"]
            values = [job["job"], route["providerInstanceId"], route["model"], job["status"],
                      round(job["durationMs"] / 1000, 1), job["inputTokens"], job["outputTokens"]]
            print("| " + " | ".join("unknown" if v is None else str(v) for v in values) + " |")
        print("Requested targets and reported T3 usage only. Child transcripts are excluded.")
    return 0
