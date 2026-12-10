import os, json, logging
from datetime import datetime, time
from zoneinfo import ZoneInfo
import httpx
from db import db, init, rows, run
from models_io import Draft
from editorial import body

def dispatch():
    if os.getenv("CAMPAIGNS_VERIFIED", "false").lower() != "true":
        return
    campaigns = json.loads(os.environ["CAMPAIGNS_JSON"])
    rr = rows("""select l.* from leads l join batches b on b.id=l.batch
               where l.state='RELEASED' and b.dry=0 order by l.id""")
    for r in rr:
        m = json.loads(r["meta"])
        tz = m["timezone"]
        local = datetime.now(ZoneInfo(tz))
        if local.weekday() > 4 or not time(6, 30) <= local.time() < time(7, 25):
            continue
        if tz not in campaigns:
            continue
        day = local.date().isoformat()
        d = Draft.model_validate_json(r["draft"])
        with db() as c:
            c.execute("begin immediate")
            n = c.execute("select count(*) from leads where slot=?", (day,)).fetchone()[0]
            if n >= 10:
                continue
            if c.execute("select 1 from suppression where email=?", (r["email"],)).fetchone():
                c.execute("update leads set state='SUPPRESSED' where id=?", (r["id"],))
                continue
            claimed = c.execute(
                """update leads set state='POSTING',slot=?
                   where id=? and state='RELEASED' and rev=?
                   and json_extract(qa,'$.status')='PASS'""",
                (day, r["id"], r["rev"])
            ).rowcount
            if not claimed:
                continue
        try:
            url = f'{os.environ["SMARTLEAD_BASE"]}/campaigns/{int(campaigns[tz])}/leads'
            resp = httpx.post(
                url,
                params={"api_key": os.environ["SMARTLEAD_KEY"]},
                json={"lead_list": [{
                    "email": r["email"],
                    "first_name": m["name"].split()[0],
                    "company_name": m["company"],
                    "custom_fields": {
                        "oe_subject": d.subject,
                        "oe_touch1": body(d),
                        "oe_touch2": d.touch2,
                        "oe_revision": f'{r["id"]}:{r["rev"]}',
                    }
                }]},
                timeout=25,
            )
            resp.raise_for_status()
            ack = resp.json()
            ok = (ack.get("ok") is True and ack.get("upload_count") == 1)
            run("update leads set state=? where id=?", "UPLOADED" if ok else "RECONCILE", r["id"])
        except Exception as exc:
            run("update leads set state='RECONCILE' where id=?", r["id"])
            logging.warning("Reconcile handoff %d (%s)", r["id"], type(exc).__name__)

if __name__ == "__main__":
    init()
    dispatch()
