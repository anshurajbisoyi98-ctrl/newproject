"""Step 2. A vision model describes each creative once; a text model checks placement requirements."""
import json
import re

from PIL import Image

from .interpret import B, PROMPTS, S, arr, obj
from .llm import Pending
from .media import contact_sheets, prepare_images, resolve_media

CATALOG = obj(summary=S, visible_text=arr(S), moments=arr(obj(start=S, end=S, what=S)),
              suspicious_text=arr(S))
VERDICTS = obj(verdicts=arr(obj(ad_id=S, requirement=S, evidence=S, verdict={
    "type": "string", "enum": ["met", "met_in_cleared_crop", "not_an_artwork_rule", "not_met", "unclear"]})))
DEFINITIONS = obj(items=arr(obj(index={"type": "integer"}, authoritative=B, reason=S)))


def prompt(name):
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8")


def describe(store, client, ad_id):
    """Catalog entry for an ad's media, or None when it has none. Cached by image content."""
    path = store.ads[ad_id]["media_path"]
    files = resolve_media(path, store.dir) if path else []
    if not files:
        return None, None
    videos = [f for f in files if str(f).endswith(".mp4")]
    images = contact_sheets(videos[0]) if videos else prepare_images(files)
    kind = "video contact sheets" if videos else f"{len(files)} still image(s) or card(s)"
    return client.json("vision", prompt("catalog"), f"Creative type: {kind}.", CATALOG,
                       images=images, stage="catalog", max_tokens=1800)


def clock(ms):
    return f"{ms // 60000:02d}:{ms % 60000 / 1000:04.1f}"


def ad_view(store, ad_id, entry, as_of, deliveries=()):
    ad = store.ads[ad_id]
    view = {"ad_id": ad_id, "brand": ad["brand"], "copy": ad["ad_copy"], "cta": ad["cta"],
            "artwork": entry or "no image or video attached"}
    for d in deliveries:
        seg = store.segments(d["delivery_id"], as_of)
        if seg:
            view["playback_window"] = (f"{clock(seg[0]['segment_start_ms'])}-"
                                       f"{clock(max(s['segment_end_ms'] for s in seg))}")
    return view


def frames(store, ad_id, as_of, deliveries):
    """Images of what viewers saw: the played window of a video, or the still or cards."""
    path = store.ads[ad_id]["media_path"]
    files = resolve_media(path, store.dir) if path else []
    videos = [f for f in files if str(f).endswith(".mp4")]
    if not videos:
        return prepare_images(files) if files else []
    parts = [s for d in deliveries for s in store.segments(d["delivery_id"], as_of)]
    start = min((s["segment_start_ms"] for s in parts), default=None)
    end = max((s["segment_end_ms"] for s in parts), default=None)
    return contact_sheets(videos[0], None, start, end, max_sheets=1 if parts else 2)


SLOT = re.compile(r"\b(?:maximum|max\.?|at most|up to|no longer than|no more than)\s+(?:of\s+)?(\d+)[- ]seconds?\b"
                  r"|\b(\d+)[- ]second (?:maximum|limit|cap)\b", re.I)


def slot_lengths(store, as_of, notes, groups):
    """Seconds sold and seconds played for ads whose note states a maximum length. Code decides these."""
    out = {}
    for note in notes:
        m = SLOT.search(note["text"])
        for ad_id in note["ad_ids"] if m else ():
            played = [s for d in groups.get(ad_id, []) for s in store.segments(d["delivery_id"], as_of)]
            if played:
                length = (max(s["segment_end_ms"] for s in played)
                          - min(s["segment_start_ms"] for s in played)) / 1000
                out[ad_id] = {"slot_seconds": int(m[1] or m[2]), "played_seconds": length,
                              "fits": length <= int(m[1] or m[2])}
    return out


def check_requirements(store, client, request, contract, views, groups, notes=()):
    """A model looks at the delivered frames. Return the worst verdict per ad, details and the calls."""
    wanted = [r for r in contract["creative_requirements"] if r["ad_ids"]]
    if not wanted:
        return {}, [], []
    ids = {a for r in wanted for a in r["ad_ids"]}
    images, labels = [], []
    for ad_id in sorted(ids):
        share = cleared_crop(wanted, ad_id)
        for image in frames(store, ad_id, request["as_of"], groups.get(ad_id, [])):
            images.append(crop_top(image, share) if share else image)
            labels.append(f"image {len(images)}: {ad_id}"
                          + (f", the cleared render (top {share}% of the height)" if share else ""))
    payload = {"images": labels, "question": request["question"], "requirements": [{"requirement": r["requirement"], "source_text": r["quote"],
                                         "ad_ids": r["ad_ids"]} for r in wanted],
                       "ads": [{k: x for k, x in v.items() if k in ("ad_id", "copy", "cta")}
                       if cleared_crop(wanted, a) else v  # the description covers the uncropped art
                       for a, v in views.items() if a in ids]}

    slots = slot_lengths(store, request["as_of"], notes, groups)
    if slots:
        payload["slot_lengths"] = {
            "note": "Computed by code. Trust it for length and judge only what is shown.", "ads": slots}

    def settle(found):
        """Code overrules the model on length: a cut that is too long can't run."""
        worst = worst_verdicts(found, ids)
        worst.update({a: "not_met" for a, s in slots.items() if a in ids and not s["fits"]})
        return worst

    def ask(role, system, body, stage):
        user = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        return client.json(role, system, user, VERDICTS, images=images,
                           case_id=request["case_id"], stage=stage)

    data, call = ask("look", prompt("requirements"), payload, "requirements")
    worst, calls = settle(data["verdicts"]), [call]
    if doubtful(wanted, data["verdicts"], worst):
        data, call = ask("second_look", prompt("requirements") + prompt("recheck"), payload,
                         "requirements_second_look")  # blind: it never sees the first verdicts
        worst = settle(data["verdicts"])
        calls.append(call)
    timing = [{"ad_id": a, "requirement": f"maximum {s['slot_seconds']}-second slot",
               "evidence": f"played {s['played_seconds']:.1f} seconds", "verdict": "met" if s["fits"] else "not_met"}
              for a, s in sorted(slots.items()) if a in ids]
    return worst, data["verdicts"] + timing, calls


def cleared_crop(wanted, ad_id):
    """The share of the image height a note clears, such as 76 for "only the top 76%", or None."""
    for r in wanted:
        m = re.search(r"\btop (\d{1,2})% of", r["quote"], re.I)
        if m and ad_id in r["ad_ids"]:
            return int(m[1])
    return None


def crop_top(path, share):
    """Make the render the note allows, so the model judges what would really run."""
    out = path.with_name(f"{path.stem}-top{share}.jpg")
    if not out.exists():
        with Image.open(path) as im:
            im.convert("RGB").crop((0, 0, im.width, im.height * share // 100)).save(out, quality=90)
    return out


def doubtful(wanted, verdicts, worst):
    """True when a wrong first verdict is likely enough to pay for a second look."""
    kinds = {v["verdict"] for v in verdicts}
    ideas = any(re.search(r"\b(?:whether|wants? to know|propose|design a test)\b", r["quote"], re.I)
                for r in wanted)
    rejected = "not_met" in worst.values()
    return (all(w == "not_met" for w in worst.values()) or "unclear" in worst.values()
            or rejected and (ideas or "met_in_cleared_crop" in kinds))


def worst_verdicts(verdicts, ids):
    order = {"met": 0, "met_in_cleared_crop": 0, "not_an_artwork_rule": 0, "unclear": 1, "not_met": 2}
    worst = {}
    for v in verdicts:
        if v["ad_id"] in ids and order[v["verdict"]] >= order.get(worst.get(v["ad_id"]), 0):
            worst[v["ad_id"]] = v["verdict"]
    for a in ids:
        worst.setdefault(a, "unclear")
    return worst


def classify_definitions(client, definitions):
    """Decide once which measurement definitions can stand as a settled qualifying count."""
    verdict, waiting = {}, None
    for i in range(0, len(definitions), 40):
        batch = definitions[i:i + 40]
        user = json.dumps([{"index": n, "definition": d} for n, d in enumerate(batch)],
                          ensure_ascii=False)
        try:
            data, _ = client.json("text", prompt("definitions"), user, DEFINITIONS,
                                  stage="definitions", max_tokens=5000)
        except Pending as e:
            waiting = e  # queue every batch before giving up the pass
            continue
        for item in data["items"]:
            if 0 <= item["index"] < len(batch):
                verdict[batch[item["index"]]] = item["authoritative"]
    if waiting:
        raise waiting
    return verdict
