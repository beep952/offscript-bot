import os, re
from datetime import date
from urllib.parse import urlparse
from zoneinfo import ZoneInfo
import httpx
from pydantic import Field
from db import budget, charge
from models_io import Gate, Strict, ask
from apollo_fetch import reveal_email

class Skip(Exception): pass
class Hold(Exception): pass

class DiscoveryPick(Strict):
    episode_url: str | None
    published_year: int | None
    reason: str

class SpeakerFilter(Strict):
    founder_block_ids: list[int]
    founder_share_pct: float = Field(ge=0, le=100)

EU = set("AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT "
         "RO SK SI ES SE".split())

def qualify(i, m):
    ZoneInfo(m["timezone"])
    if not m.get("apollo_id"):
        if not re.fullmatch(r"[^@\s/\\]+@[^@\s/\\]+\.[^@\s/\\]+", m["email"]):
            raise Hold("Invalid email")
        if m["email_verified"].lower() != "true":
            raise Hold("Unverified address")
    if (m["country"] not in EU | {"US", "CA", "GB", "UK"} or
        m["b2b"].lower() != "true" or not 15 <= int(m["employees"]) <= 150 or
        not re.search(r"\b(founder|ceo|chief executive officer)\b", m["role"], re.I)):
        raise Skip("Base ICP mismatch")
    if m.get("arr") and not 2_000_000 <= float(m["arr"]) <= 15_000_000:
        raise Skip("Outside brief ARR band")
    age = (date.today() - date.fromisoformat(m["signal_verified_on"])).days
    if not 0 <= age <= 30 or not m["signal_url"].startswith("https://"):
        raise Hold("Stale or missing current signal evidence")
    g = ask(i, "qualifier", Gate, m, 350)
    if g.decision == "SKIP":
        raise Skip(g.reason)
    if (g.decision != "GO" or g.signal == "Unverified" or
        not g.evidence_quote.strip() or g.evidence_quote not in m["signal_snippet"]):
        raise Hold("Signal not evidenced")
    return g

def discover(i, m):
    if m.get("episode_url", "").startswith("https://"):
        return m["episode_url"]
    candidates = []
    for suffix in ("site:youtube.com/watch interview",
                   "podcast interview Apple Spotify RSS"):
        price = float(os.environ["SEARCH_USD_PER_REQUEST"])
        budget(i, price)
        r = httpx.get(
            "https://api.search.brave.com/res/v1/web/search",
            headers={"X-Subscription-Token": os.environ["BRAVE_KEY"]},
            params={"q": f'"{m["name"]}" "{m["company"]}" {suffix}', "count": 6},
            timeout=20,
        )
        r.raise_for_status()
        charge(i, "search", price)
        for x in r.json().get("web", {}).get("results", []):
            candidates.append({
                "title": x.get("title", ""),
                "url": x.get("url", ""),
                "description": x.get("description", ""),
            })
    if not candidates:
        raise Skip("No podcast or YouTube search results")
    pick = ask(i, "discover", DiscoveryPick, {
        "founder": m["name"],
        "company": m["company"],
        "results": candidates[:12],
    }, 250)
    if not pick.episode_url:
        raise Skip(f"No valid 2025-2026 appearance: {pick.reason}")
    if pick.published_year and pick.published_year not in {2025, 2026}:
        raise Skip("Appearance outside 2025-2026 window")
    return pick.episode_url

def ensure_email(m):
    if not m.get("apollo_id"):
        return m["email"]
    email, verified = reveal_email(m["apollo_id"])
    if not email:
        raise Skip("No email found on Apollo match")
    if not verified:
        raise Hold("Apollo email not verified")
    m["email"] = email
    m["email_verified"] = "true"
    return email

def transcript(i, m, url):
    host = (urlparse(url).hostname or "").lower()
    if host in {"youtube.com", "www.youtube.com", "youtu.be", "m.youtube.com"}:
        price = float(os.environ["CAPTION_USD_PER_REQUEST"])
        budget(i, price)
        r = httpx.get(
            "https://api.supadata.ai/v1/transcript",
            headers={"x-api-key": os.environ["SUPADATA_KEY"]},
            params={"url": url, "text": "false", "mode": "native"},
            timeout=60,
        )
        r.raise_for_status()
        charge(i, "captions", price)
        return [(s["offset"] / 1000, (s["offset"] + s["duration"]) / 1000, s["text"])
                for s in r.json()["content"]]
    audio_url = m.get("public_audio_url", "")
    if not audio_url.startswith("https://"):
        raise Hold("Non-YouTube episode requires direct public_audio_url")
    hours = float(m.get("public_audio_hours") or 1.0)
    price = hours * float(os.environ["GROQ_USD_PER_HOUR"])
    budget(i, price)
    buf = bytearray()
    with httpx.stream("GET", audio_url, timeout=60) as stream:
        stream.raise_for_status()
        for chunk in stream.iter_bytes():
            buf.extend(chunk)
            if len(buf) > 24_000_000:
                raise Hold("Audio exceeds 24MB adapter limit")
    r = httpx.post(
        "https://api.groq.com/openai/v1/audio/transcriptions",
        headers={"Authorization": "Bearer " + os.environ["GROQ_KEY"]},
        data={"model": "whisper-large-v3-turbo", "response_format": "verbose_json"},
        files={"file": ("talk.mp3", bytes(buf), "audio/mpeg")},
        timeout=180,
    )
    r.raise_for_status()
    charge(i, "groq", price)
    return [(s["start"], s["end"], s["text"]) for s in r.json()["segments"]]

def guest_material(i, m, seg):
    full_text = " ".join(t for _, _, t in seg)
    if len(full_text.split()) < 1500:
        raise Skip("Transcript under 1,500 words")
    blocks = []
    cur_id, cur_text = 0, []
    for start, _, text in seg:
        bid = int(start // 60)
        if bid != cur_id and cur_text:
            blocks.append({"id": cur_id, "text": " ".join(cur_text)})
            cur_id, cur_text = bid, []
        cur_text.append(text.strip())
    if cur_text:
        blocks.append({"id": cur_id, "text": " ".join(cur_text)})
    res = ask(i, "speaker", SpeakerFilter, {
        "founder": m["name"],
        "company": m["company"],
        "blocks": blocks,
    }, 600)
    if res.founder_share_pct < 30 or not res.founder_block_ids:
        raise Skip("Founder speaking time below 30%")
    keep = set(res.founder_block_ids)
    guest = "\n".join(b["text"] for b in blocks if b["id"] in keep)
    if not guest.strip():
        raise Hold("No founder blocks matched")
    return guest
