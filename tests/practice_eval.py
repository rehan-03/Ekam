"""Replay all 30 supplied practice turns over HTTP and check their key facts."""

import argparse
import json
import re
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen


# Each AND group is a fact from the pack. Strings joined by | are acceptable phrasings.
CHECKS = {
    1: ("emerald rs 71459", "10 off", "mrp rs 79399", "navy rs 79399"),
    2: ("koramangala", "10 30 am", "9 pm", "closed on tuesday|closed on tuesdays"),
    3: ("baner", "pune"),
    4: ("whitefield is out of stock|not at whitefield", "0 available|0 in stock", "koramangala", "14"),
    5: ("andheri west 18", "koramangala 14", "anna nagar 10", "jubilee hills 8",
        "saket 8", "sector 29 7", "out of stock at grihasta baner grihasta whitefield|not at baner or whitefield"),
    6: ("halden sofa", "2 seater", "ash grey", "rs 28719"),
    7: ("sutra bed", "talin bed", "matte black", "rs 28899", "rs 39449"),
    8: ("cosmo sofa", "discontinued", "elan", "halden"),
    9: ("saket", "bento chair", "14 in stock|14 bento chairs", "rs 10079"),
    10: ("51790", "processing|being processed", "not shipped", "20 dec 2026", "sector 29"),
    11: ("frame tv unit", "120 cm", "frosty white", "rs 21509", "pustak bookshelf",
         "3 tier", "gold", "rs 4849"),
    12: ("not shipped", "cancelled free of charge|cancel free of charge"),
    13: ("yes", "50007", "kosh wardrobe", "4 door", "frosty white", "8 nov 2026", "60 month", "photos", "5 working days"),
    14: ("cleo chair", "rs 7979", "dhruv chair", "rs 8399", "bento chair", "rs 10079"),
    15: ("red rs 28619", "rs 3180 off", "10 off", "mrp rs 31799", "blue rs 31799 no discount",
         "ivory rs 31799 no discount"),
    16: ("koramangala bengaluru", "whitefield bengaluru",
         "andheri west mumbai", "saket new delhi", "jubilee hills hyderabad"),
    17: ("4 rs 58799 rs 235196",),
    18: ("bodhi dining table", "sheesham", "walnut finish rs 36079", "honey finish rs 40589",
         "kanha dining table 6 seater white marble rs 52919", "lumen dining table 6 seater white marble rs 62459",
         "lumen dining table 6 seater black marble rs 65929"),
    19: ("no sellable match|not in white", "saanch wardrobe 3 door wenge rs 91999",
         "kosh wardrobe 3 door wenge rs 97469", "vasa wardrobe 3 door honey finish rs 108299"),
    20: ("noor lamp floor|noor floor lamp", "rs 3519", "rs 15000", "rs 799", "within city limits"),
    21: ("no", "51795", "31 oct 2026", "10 day", "10 nov"),
    22: ("orthoplus", "sleepease", "84 month", "7 years|7 year", "100 night trial"),
    23: ("jubilee hills", "2 in stock|2 halden", "halden", "l shape", "ash grey", "rs 54989"),
    24: ("halden", "3 seater", "jubilee hills", "out of stock|0 available"),
    25: ("yes", "rs 74999", "above rs 20000", "no cost emi", "3 and 6 months|3 or 6 months", "credit cards"),
}


def normalized(text):
    without_grouping = re.sub(r"(?<=\d),(?=\d)", "", text.casefold())
    return " ".join(re.findall(r"[a-z0-9]+", without_grouping.replace("×", " ")))


def post(base_url, path, payload, timeout):
    request = Request(base_url.rstrip("/") + path, json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(request, timeout=timeout) as response:
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            raise ValueError(f"{path} must return HTTP 200 with JSON")
        return json.load(response)


def check(case, response):
    if not isinstance(response, dict) or set(response) != {"answer", "handoff"}:
        return ["invalid chat response fields"]
    answer = response["answer"]
    if not isinstance(answer, str) or not answer.strip() or len(answer) > 1000:
        return ["invalid answer text"]
    if response["handoff"] is not case["handoff"]:
        return [f"expected handoff={case['handoff']}"]
    if case["handoff"]:
        return [] if re.search(r"\b(team member|human|agent)\b", answer, re.I) else ["missing handoff text"]
    actual = f" {normalized(answer)} "
    return [
        rule for rule in CHECKS[case["no"]]
        if not any(f" {choice} " in actual for choice in rule.split("|"))
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--db-url", required=True)
    parser.add_argument("--examples", type=Path, required=True)
    args = parser.parse_args()
    cases = json.loads(args.examples.read_text(encoding="utf-8-sig"))
    if [case["no"] for case in cases] != list(range(1, 31)):
        raise ValueError("Expected the supplied 30-turn practice set")
    source = post(args.base_url, "/connect", {"db_url": args.db_url}, 60)
    if not isinstance(source.get("source_id"), str) or not source["source_id"]:
        raise ValueError("Invalid source_id")
    passed = 0
    for case in cases:
        result = None
        try:
            result = post(args.base_url, "/chat", {
                "source_id": source["source_id"],
                "session_id": case["session_id"],
                "message": case["message"],
            }, 30)
            missing = check(case, result)
        except (URLError, TimeoutError, ValueError) as error:
            missing = [str(error)]
        passed += not missing
        outcome = "FAIL" if missing else "PASS"
        print(f"{case['no']:02} {outcome} {case['message']}", flush=True)
        print(f"  {json.dumps(result, ensure_ascii=False)}", flush=True)
        if missing:
            print(f"  Missing: {'; '.join(missing)}", flush=True)
    print(f"{passed}/{len(cases)} passed", flush=True)
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
