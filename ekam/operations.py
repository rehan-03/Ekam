"""Turn semantic field selections into a small set of typed operations."""
import re

from .database import identifier_words
from .retail_schema import NUMBER_TYPES


def words(text):
    return {(w if w.endswith("ss") else w.removesuffix("s")) for w in identifier_words(text) if len(w) > 2}


def refine(question, available, plan, filtered):
    chosen = plan["fields"]
    fields = [n for n in chosen if n in available]
    if not fields:
        return plan
    q = question.casefold()
    tokens = words(q)

    def pick(group, vocabulary):
        return [n for n in group if words(available[n].column) & vocabulary]

    def numeric(group):
        return [n for n in group if available[n].kind in NUMBER_TYPES]

    def result(op, cols):
        return {"op": op, "fields": cols}

    def one(group):
        return group[0] if len(group) == 1 else None

    numbers = numeric(available)
    selected = numeric(fields)
    flags = [n for n in fields if available[n].kind == "boolean"]
    matching = [n for n in available if available[n].kind == "boolean"
                and (words(available[n].column) - {"ha", "can", "allow", "offer", "provide"}) & tokens]
    asking_list = re.search(r"\b(which|where|list|what locations)\b", q)
    if asking_list and len(matching) == 1:
        return result("true_list", matching)
    if flags and not matching:
        fields = [n for n in fields if n not in flags]
    if len(matching) == 1 and matching[0] in flags:
        return result("get", matching)
    if not fields:
        return result("none", [])
    if re.search(r"\b(what time|when|kitne baje)\b",q) and not any(
            available[n].kind.startswith(("time","date")) or "day" in available[n].label
            for n in fields) and not tokens.intersection({"day","week","closed","open"}):
        return result("none", [])
    if any(re.search(r"\b(address|street)\b", available[n].label) for n in fields) and (
            "where" in tokens or "address" in q):
        tables = {available[n].table for n in fields}
        location = [n for n in pick(available, {"address","street","city","town","name"})
                    if available[n].table in tables]
        if 1 <= len(location) <= 4:
            return result("get", (location + [n for n in fields if available[n].kind.startswith(("time","date")) and n not in location])[:4])
    dates = [n for n in fields if available[n].kind == "date"]
    if len(dates) == 2 and re.search(r"\b(duration|how many|how long)\b", q):
        return result("difference", dates)
    base = {"cost","price","charge","fee","tuition","total","due","billed","amount","rate"}
    paid = {"paid","deposit","received","prepaid"}
    if re.search(r"\b(unpaid|paid|outstanding|owe|owed|balance|left to pay|remaining amount|still due)\b",q):
        part = one(pick(selected,paid)) or one(pick(numbers,paid))
        whole = one([n for n in pick(selected,base) if n != part])
        whole = whole or one([n for n in pick(numbers,base) if n != part])
        if part and whole and part != whole and selected:
            if re.search(r"\b(percent|percentage|fraction)\b",q):
                return result("percent",[part,whole])
            if re.search(r"\b(unpaid|outstanding|owe|owed|balance|left|remaining|still due)\b",q):
                return result("difference",[whole,part])
    if re.search(r"\b(how many|how long|duration)\b",q) and len(dates) < 2:
        related = {available[n].table for n in fields}
        interval = [n for n in available if available[n].table in related and available[n].kind=="date"]
        if len(interval) == 2 and re.search(r"\b(days|nights|duration|how long)\b",q):
            return result("difference",interval)
    if re.search(r"\b(ready|cancelled|canceled|confirmed|active|completed|status|stage)\b",q):
        state = one(pick(available,{"state","status","stage"}))
        if state and filtered and any(f.table == available[state].table for f in filtered):
            return result("get",[state])
    if filtered and re.search(r"\b(how much|cost|price|total)\b",q):
        anchored = {f.table for f in filtered}
        relevant = [n for n in numbers if available[n].table in anchored]
        fixed = one(pick(relevant,{"setup","fixed","flat"}))
        rate = one(pick(relevant,{"rate","price"}))
        if rate and fixed and rate != fixed:
            if re.search(r"\b(including|plus|include|with)\b",q):
                return result("scale_add",[rate,fixed])
            if re.search(r"\b(before|without|excluding)\b",q):
                return result("get",[rate])
        if re.search(r"\b(price|cost|how much)\b",q) and not pick(selected,base) and not dates:
            return result("none",[])
    if re.search(r"\b(how many|available|any|free)\b",q) and not re.search(r"\b(total|across)\b",q):
        availability = one(pick(selected,{"available","vacant","remaining"}))
        if availability:
            return result("get",[availability])
    if not selected:
        return result("get", fields)
    same = [n for n in numbers if available[n].table in {available[f].table for f in selected}]
    if re.search(r"\b(total|overall|per|each|combined)\b", q):
        counts = pick(same, {"count","quantity","units","qty"})
        for count in counts:
            item = words(available[count].column) - {"count","quantity","unit","qty"}
            if item & tokens or any(words(available[n].column) & item for n in selected if n!=count):
                measure = one([n for n in selected if n != count])
                if measure and re.search(r"\bper\b",q) and pick([measure],base):
                    return result("divide",[measure,count])
                if measure and "total" in tokens and words(available[measure].column) & item:
                    return result("multiply",[measure,count])
    total = one(pick(same,{"capacity","limit","maximum"}))
    used = one(pick(same,{"enrolled","booked","taken","used","occupied","reserved","sold"}))
    if total and used and (total in selected or used in selected) and re.search(
            r"\b(available|remaining|free|left|remain|open)\b",q):
        if re.search(r"\b(if|after)\b",q):
            return result("remaining",[total,used])
        if re.search(r"\b(most|largest|highest)\b", q):
            return result("max_difference",[total,used])
        return result("difference",[total,used])
    available_count = one(pick(same,{"available","vacant","free","remaining"}))
    if available_count and re.search(r"\b(across|combined|total|altogether)\b",q):
        return result("sum",[available_count])
    if re.search(r"\b(most|highest|largest|greatest|lowest|least|cheapest|smallest)\b",q) and len(selected)==1:
        return result("max" if re.search(r"\b(most|highest|largest|greatest)\b",q) else "min",selected)
    if filtered and re.search(r"\b(cost|much|price|total|pay|charge)\b",q):
        fixed = pick(same,{"setup","flat","fixed","base"})
        variable = [n for n in pick(same,{"price","rate","unit","nightly","daily","hourly"}) if n not in fixed]
        if one(fixed) and one(variable) and re.search(r"\b(including|include|plus|with)\b",q):
            return result("scale_add",[variable[0],fixed[0]])
        if one(variable) and re.search(r"\b(before|excluding|without)\b",q):
            return result("get",variable)
        if one(variable) and variable[0] in fields and re.search(r"\b(for|cost of)\b",q) and re.search(
                r"\b(\d+|two|three|four|five|six|seven|eight|nine|ten)\b",q):
            return result("scale",variable)
    if len(selected)==1 and re.search(r"\b(across|combined|sum of)\b",q):
        return result("sum",selected)
    return result("get",fields)
