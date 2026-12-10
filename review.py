import asyncio, json, os, sys
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as K, ForceReply
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters
from db import init, rows, run, one
from models_io import Draft, Angles, Audit
from editorial import generate, body, lint

OWNER = int(os.environ["TELEGRAM_CHAT_ID"])

def allowed(u):
    return (u.effective_chat and u.effective_user and
            u.effective_chat.type == "private" and
            u.effective_chat.id == OWNER == u.effective_user.id)

def chunks(s, limit=3850):
    buf = []; size = 0
    for ch in s:
        k = 2 if ord(ch) > 65535 else 1
        if size + k > limit:
            yield "".join(buf); buf = []; size = 0
        buf.append(ch); size += k
    if buf:
        yield "".join(buf)

async def card(ctx, r):
    m = json.loads(r["meta"]); d = Draft.model_validate_json(r["draft"])
    a = Angles.model_validate_json(r["angle"]); q = Audit.model_validate_json(r["qa"])
    label = f'{r["id"]}:{r["rev"]}'
    buttons = [B("Edit", callback_data="edit:" + label), B("Skip", callback_data="skip:" + label)]
    if q.status == "PASS":
        buttons.insert(0, B("Approve", callback_data="approve:" + label))
    text = (f'{m["name"]} | {m["company"]} | {r["email"]} | {m["signal"]}\n'
            f'{r["source"]}\n"{a.candidates[a.selected].quote}"\n\n'
            f'Touch 1: {d.subject}\n\n{body(d)}\n\nTouch 2 (T+7)\n{d.touch2}'
            f'\n\nQA: {q.status}\n' + "\n".join(q.notes))
    parts = list(chunks(text))
    for idx, p in enumerate(parts):
        await ctx.bot.send_message(OWNER, p, reply_markup=K([buttons]) if idx == len(parts) - 1 else None)

async def confirm(ctx, batch):
    n = rows("select count(*) n from leads where batch=? and state='APPROVED'", batch)[0]["n"]
    await ctx.bot.send_message(
        OWNER,
        f"{n} approved in {batch}.",
        reply_markup=K([[B("Push Approved to Campaign", callback_data="push:" + batch)]]) if n else None
    )

async def nxt(ctx, batch):
    r = rows("select * from leads where batch=? and state='PENDING' order by id limit 1", batch)
    if r:
        await card(ctx, r[0])
    else:
        await confirm(ctx, batch)

async def command(u, ctx):
    if not allowed(u):
        return
    batches = rows("select id from batches order by id desc limit 1")
    if not batches:
        return
    batch = ctx.args[0] if ctx.args else batches[0]["id"]
    if u.message.text.startswith("/push"):
        await confirm(ctx, batch)
    else:
        await nxt(ctx, batch)

async def callback(u, ctx):
    q = u.callback_query
    if not allowed(u):
        await q.answer("Unavailable")
        return
    await q.answer()
    op, rest = q.data.split(":", 1)
    if op == "next":
        await nxt(ctx, rest)
        return
    if op == "push":
        dry = rows("select dry from batches where id=?", rest)[0]["dry"]
        n = run("""update leads set state=? where batch=? and state='APPROVED'
                 and json_extract(qa,'$.status')='PASS'""",
                "SIMULATED" if dry else "RELEASED", rest)
        await q.edit_message_text(f"{n} {'simulated; no API call' if dry else 'released to dispatch queue'}.")
        return
    i, v = map(int, rest.split(":"))
    r = one(i)
    if r["state"] != "PENDING" or r["rev"] != v:
        await ctx.bot.send_message(OWNER, "Stale card. Use /review.")
        return
    if op == "edit":
        msg = await ctx.bot.send_message(
            OWNER,
            "Reply to this message with your revised Touch 1 or an edit instruction.\n"
            "Use EXACT: followed by the complete Touch 1 body, or EDIT: followed by an instruction.",
            reply_markup=ForceReply(selective=True)
        )
        run("insert into edits values(?,?,?)", msg.message_id, i, v)
        return
    if op not in {"approve", "skip"}:
        return
    if op == "approve" and json.loads(r["qa"])["status"] != "PASS":
        return
    state = "APPROVED" if op == "approve" else "SKIPPED"
    n = run("update leads set state=? where id=? and rev=? and state='PENDING'", state, i, v)
    if n:
        await q.edit_message_reply_markup(reply_markup=None)
        await ctx.bot.send_message(OWNER, f"{state}: {r['email']}")
        await nxt(ctx, r["batch"])

async def edit(u, ctx):
    if not allowed(u) or not u.message.reply_to_message:
        return
    pid = u.message.reply_to_message.message_id
    e = rows("select * from edits where prompt=?", pid)
    if not e:
        return
    i, v = e[0]["lead"], e[0]["rev"]
    r = one(i)
    if r["state"] != "PENDING" or r["rev"] != v:
        await u.message.reply_text("Stale edit. Use /review.")
        return
    instruction = u.message.text.strip()
    exact = instruction.startswith("EXACT:")
    if not exact and not instruction.startswith("EDIT:"):
        await u.message.reply_text("Reply to the original prompt with EXACT: or EDIT:.")
        return
    d = Draft.model_validate_json(r["draft"])
    a = Angles.model_validate_json(r["angle"])
    dry = rows("select dry from batches where id=?", r["batch"])[0]["dry"]
    try:
        if dry:
            if exact:
                old = body(d)
                suffix = old[len(d.opening):]
                replacement = instruction[6:].strip()
                if not replacement.endswith(suffix):
                    raise ValueError("Dry-run EXACT supports opening changes only")
                d.opening = replacement[:-len(suffix)]
            else:
                d.opening = "Hi " + json.loads(r["meta"])["name"].split()[0] + ",\n\nI edited your renewal export story into a LinkedIn post."
            failures = lint(d, r["turns"])
            qa = Audit(status="NEEDS_REVIEW" if failures else "PASS", notes=failures)
        else:
            a, d, qa = await asyncio.to_thread(
                generate, i, json.loads(r["meta"]), r["turns"], a,
                {"request": instruction, "existing": d.model_dump()}
            )
            if exact and body(d) != instruction[6:].strip():
                raise ValueError("Exact replacement was not preserved")
        n = run("""update leads set draft=?,qa=?,rev=rev+1
                 where id=? and rev=? and state='PENDING'""",
                d.model_dump_json(), qa.model_dump_json(), i, v)
        if n:
            run("delete from edits where prompt=?", pid)
            await card(ctx, one(i))
    except Exception as err:
        await u.message.reply_text(f"Edit not saved ({type(err).__name__}). Existing revision retained.")

if __name__ == "__main__":
    if "--dry-run" in sys.argv:
        os.environ["DB_PATH"] = "var/dry.sqlite"
    init()
    app = Application.builder().token(os.environ["TELEGRAM_BOT_TOKEN"]).build()
    app.add_handler(CommandHandler(["review", "push", "start"], command))
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, edit))
    app.run_polling()
