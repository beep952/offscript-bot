import argparse, asyncio, csv, json, os, logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo
from telegram import Bot, InlineKeyboardButton as B, InlineKeyboardMarkup as K
from db import db, init, rows, run, dump
from apollo_fetch import search_candidates
from intake import qualify, discover, ensure_email, transcript, guest_material, Skip
from editorial import generate, lint, CTA
from models_io import Draft, Angles, Audit

MMT = ZoneInfo("Asia/Yangon")

def fixture(n):
    name = ["Alex Example", "Robin Example", "Sam Example"][n]
    paras = [
      ["I pulled our sales engineer off the next demo after I watched her spend the first twenty minutes rebuilding a customer's spreadsheet.",
       "She had done the same thing the previous Thursday, with a different buyer sitting quietly on the other end of the call."],
      ["I asked her to walk me through the sheet while the formulas were still on her screen and the customer was still available.",
       "The buyer had entered the same renewal twice because the export used the invoice date in one column and the contract date in another."],
      ["We took the two exports into our planning meeting and asked the engineer who owned billing to reproduce the duplicate with us.",
       "He could see both dates in the underlying record, and he changed the export so the person reading it could see them together."],
      ["I sat in on the next renewal call with the same buyer and asked her to bring the sheet she actually used at month end.",
       "She found the invoice on the first pass and spent the rest of the call walking us through the accounts she still needed to reconcile."]]
    guest = " ".join(s for p in paras for s in p)
    m = dict(name=name, company=f"Fixture {n+1}", email=f"fixture{n+1}@example.invalid",
             timezone="America/New_York", signal="First Sales/CRO Hire")
    d = Draft(subject="renewal exports", opening=f"Hi {name.split()[0]},\n\nYour renewal export story stayed with me. I edited that section into a LinkedIn post.",
      paragraphs=[[{"text": s, "quote": s} for s in p] for p in paras], closing=CTA,
      touch2="I can edit three more posts from the recording and send a cadence fingerprint within 48 business hours. The one-time test is $250 and needs no meeting. Worth a run, or leave it there?")
    a = Angles(ledger="Concrete, chronological fixture", candidates=[
        {"lens": 2, "hook": p[0], "quote": p[0]} for p in paras[:3]], selected=0)
    return m, guest, d, a

def process_one(batch, dry, n, m):
    email = m["email"].strip().lower()
    m["email"] = email
    with db() as c:
        c.execute("insert or ignore into leads(batch,email,meta) values(?,?,?)",
                  (batch, email, dump(m)))
        row = c.execute("select id,state,batch from leads where email=?", (email,)).fetchone()
    if row["batch"] != batch or row["state"] != "BUILD":
        return
    i = row["id"]
    try:
        if dry:
            m, g, d, a = fixture(n)
            errs = lint(d, g)
            if n == 2:
                errs.append("Fixture: founder must review the opening")
            q = Audit(status="NEEDS_REVIEW" if errs else "PASS", notes=errs)
            url = "https://example.invalid/fixture"
            raw = g
        else:
            gate = qualify(i, m)
            m["signal"] = gate.signal
            url = discover(i, m)
            real_email = ensure_email(m)
            run("update leads set email=? where id=?", real_email, i)
            segments = transcript(i, m, url)
            raw = dump(segments)
            run("update leads set source=?,raw=? where id=?", url, raw, i)
            g = guest_material(i, m, segments)
            run("update leads set turns=?,meta=? where id=?", g, dump(m), i)
            a, d, q = generate(i, m, g)
        run("""update leads set meta=?,source=?,raw=?,turns=?,angle=?,draft=?,
              qa=?,rev=1,state='PENDING' where id=?""",
            dump(m), url, raw, g, a.model_dump_json(), d.model_dump_json(),
            q.model_dump_json(), i)
    except Skip as e:
        run("update leads set state='SKIPPED',note=? where id=?", str(e), i)
    except Exception as e:
        logging.warning("Held lead %d: %s", i, type(e).__name__)
        note = str(e)[:200] if isinstance(e, ValueError) and type(e) == ValueError else type(e).__name__
        run("update leads set state='HOLD',note=? where id=?", note, i)

def build(batch, dry):
    init()
    run("insert or ignore into batches(id,dry) values(?,?)", batch, int(dry))
    if dry:
        records = [fixture(n)[0] for n in range(3)]
    elif os.getenv("APOLLO_KEY"):
        records = search_candidates(limit=80)
    else:
        with open(os.environ["INPUT_CSV"], newline="", encoding="utf-8-sig") as f:
            records = list(csv.DictReader(f))[:80]
    with ThreadPoolExecutor(max_workers=1 if dry else 5) as pool:
        futures = [pool.submit(process_one, batch, dry, n, m) for n, m in enumerate(records)]
        for f in futures:
            f.result()

async def summary(batch):
    b = rows("select * from batches where id=?", batch)
    if not b or b[0]["summary"]:
        return
    rr = rows("select state,qa from leads where batch=?", batch)
    pending = [r for r in rr if r["state"] == "PENDING"]
    p = sum(json.loads(r["qa"])["status"] == "PASS" for r in pending)
    held = sum(r["state"] in ("BUILD", "HOLD") for r in rr)
    text = (f"Weekly Batch Ready: {p} Passed QA | {len(pending)-p} Needs Review"
            f"\n{held} incomplete or held. Batch {batch}")
    kb = K([[B(f"Start Review (1/{len(pending)})", callback_data=f"next:{batch}")]]) if pending else None
    async with Bot(os.environ["TELEGRAM_BOT_TOKEN"]) as bot:
        await bot.send_message(int(os.environ["TELEGRAM_CHAT_ID"]), text, reply_markup=kb)
    run("update batches set summary=1 where id=?", batch)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--summary-only", action="store_true")
    args = ap.parse_args()
    if args.dry_run:
        os.environ["DB_PATH"] = "var/dry.sqlite"
    batch = ("dry-" if args.dry_run else "") + datetime.now(MMT).date().isoformat()
    init()
    if not args.summary_only:
        build(batch, args.dry_run)
    asyncio.run(summary(batch))
