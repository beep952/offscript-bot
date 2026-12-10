import regex as re
from models_io import Draft, Angles, Audit, ask

CTA = "Open to seeing the rest of that talk turned into a full week of LinkedIn posts?"

def post(d):
    return "\n\n".join(" ".join(s.text for s in p) for p in d.paragraphs)

def body(d):
    return "\n\n".join([d.opening, post(d), d.closing])

def norm(s):
    return " ".join(re.sub(r"[^\w\s]", "", s.casefold()).split())

def lint(d, guest):
    errors = []
    p = post(d)
    allcopy = "\n".join([d.subject, body(d), d.touch2])
    if not re.fullmatch(r"[a-z0-9]+(?: [a-z0-9]+)?", d.subject):
        errors.append("Subject must be one or two lowercase words")
    if re.search(r"[—–#]|\p{Extended_Pictographic}|\p{Regional_Indicator}", allcopy):
        errors.append("Banned punctuation, hashtag or emoji")
    if not 180 <= len(p.split()) <= 260:
        errors.append("Post length")
    if len((d.opening + " " + d.closing).split()) >= 45:
        errors.append("Touch 1 length")
    if len(d.touch2.split()) >= 65:
        errors.append("Touch 2 length")
    if d.closing != CTA:
        errors.append("Touch 1 closing")
    if re.search(r"https?://|www\.", p):
        errors.append("Link in post")
    if "$" in d.opening + d.closing:
        errors.append("Price in Touch 1 wrapper")
    if (sum(len(x) == 1 for x in d.paragraphs) > 1 or
        any(not 1 <= len(x) <= 4 for x in d.paragraphs)):
        errors.append("Paragraph structure")
    norm_guest = norm(guest)
    for para in d.paragraphs:
        for s in para:
            if not s.text.strip() or not s.quote.strip() or norm(s.quote) not in norm_guest:
                errors.append("Missing exact founder quote for sentence")
    return list(dict.fromkeys(errors))

def generate(i, meta, guest, angle=None, edit=None):
    if angle is None:
        angle = ask(i, "angle", Angles, {"guest": guest}, 900)
    norm_guest = norm(guest)
    if any(not a.quote.strip() or norm(a.quote) not in norm_guest
           for a in angle.candidates):
        raise ValueError("Angle evidence mismatch")
    ctx = {
        "profile": meta,
        "guest": guest,
        "angle": angle.model_dump(),
        "required_closing": CTA,
        "edit": edit,
    }
    draft = ask(i, "writer", Draft, ctx, 2600)
    return angle, draft, audit(i, meta, guest, draft)

def audit(i, m, g, d):
    failures = lint(d, g)
    a = ask(i, "auditor", Audit, {"draft": d.model_dump(), "guest": g, "profile": m}, 500)
    if failures or a.status != "PASS":
        return Audit(status="NEEDS_REVIEW", notes=failures + a.notes)
    return a
