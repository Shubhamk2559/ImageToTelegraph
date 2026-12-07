#!/usr/bin/env python3
"""
Image -> ImageKit -> Telegraph bot  (button-only UI)

Flow:
  New Page -> send images (each with its own link in the caption)
  -> images are uploaded to ImageKit while you send (multi-key rotation)
  -> Build Page -> Telegraph article:  image, its link, image, its link ...

First run asks for BOT TOKEN and OWNER ID in the terminal and saves them
to config.json. No .env needed.   Re-enter them with:  python3 bot.py --reset
"""
import asyncio
import json
import logging
import os
import re
import sys
import time
from html import escape
from pathlib import Path

import httpx
from telegram import (BotCommand, InlineKeyboardButton as Btn,
                      InlineKeyboardMarkup as Kb, LinkPreviewOptions, Update)
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("bot")

BASE = Path(__file__).resolve().parent
CFG_PATH = BASE / "config.json"
IKIT_URL = "https://upload.imagekit.io/api/v1/files/upload"
TELEGRAPH_APIS = ["https://api.graph.org", "https://api.telegra.ph"]
HTML = ParseMode.HTML
NOPREV = LinkPreviewOptions(is_disabled=True)
URL_RE = re.compile(r"https?://[^\s<>\"']+")
KEY_RE = re.compile(r"^[A-Za-z0-9_+/=\-]{20,100}$")  # ImageKit private key

HTTP = None   # shared httpx client (created in post_init)
SEM = None    # limits parallel uploads (created in post_init)

# --------------------------------------------------------------------------- #
#  Config
# --------------------------------------------------------------------------- #
DEFAULTS = {
    "bot_token": "",
    "owner_id": 0,
    "title": "",
    "ik_keys": [],
    "telegraph_token": "",
    "pages_built": 0,
}
CFG = dict(DEFAULTS)


def load_cfg():
    if CFG_PATH.exists():
        try:
            CFG.update(json.loads(CFG_PATH.read_text(encoding="utf-8")))
        except Exception as e:
            log.warning("Could not read config.json: %s", e)


def save_cfg():
    tmp = CFG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(CFG, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, CFG_PATH)


def wizard():
    """Ask for bot token + owner id in the terminal (first start only)."""
    if not sys.stdin.isatty():
        sys.exit("No config.json yet. Run  python3 bot.py  once in a terminal "
                 "to enter the bot token and owner ID.")
    print("\n==============================")
    print("   FIRST TIME SETUP")
    print("==============================")
    while True:
        token = input("Paste BOT TOKEN : ").strip()
        try:
            j = httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=20).json()
        except Exception as e:
            print("Network error:", e)
            continue
        if j.get("ok"):
            print("Connected as @%s" % j["result"]["username"])
            break
        print("Invalid token, try again.")
    while True:
        oid = input("Paste OWNER ID (numbers only) : ").strip()
        if oid.isdigit():
            break
        print("Owner ID must be numeric.")
    CFG["bot_token"] = token
    CFG["owner_id"] = int(oid)
    save_cfg()
    print("Saved to config.json. Starting bot...\n")


# --------------------------------------------------------------------------- #
#  Look & feel
# --------------------------------------------------------------------------- #
def fancy(t):
    """Sans-serif bold unicode font for headings."""
    out = []
    for c in t:
        o = ord(c)
        if 65 <= o <= 90:
            out.append(chr(0x1D5D4 + o - 65))
        elif 97 <= o <= 122:
            out.append(chr(0x1D5EE + o - 97))
        elif 48 <= o <= 57:
            out.append(chr(0x1D7EC + o - 48))
        else:
            out.append(c)
    return "".join(out)


LINE = "━━━━━━━━━━━━━━━━"


def mask(k):
    return f"{k[:8]}••••{k[-4:]}"


def menu_text():
    title = escape(CFG["title"]) if CFG["title"] else "<i>not set</i>"
    return (
        f"✨ {fancy('IMAGE ➜ TELEGRAPH')}\n{LINE}\n"
        f"📝 <b>Title</b>  ▸  {title}\n"
        f"🔑 <b>API keys</b>  ▸  {len(CFG['ik_keys'])}\n"
        f"📄 <b>Pages built</b>  ▸  {CFG['pages_built']}\n{LINE}\n"
        f"<i>Tap a button to continue</i> 👇"
    )


def main_kb():
    return Kb([
        [Btn("➕  New Page", callback_data="new")],
        [Btn("📝 Set Title", callback_data="title"), Btn("🔑 API Keys", callback_data="keys")],
        [Btn("❓ Help", callback_data="help")],
    ])


HELP_TEXT = (
    f"❓ {fancy('HOW IT WORKS')}\n{LINE}\n"
    "1️⃣  <b>API Keys</b> → add your ImageKit private key(s)\n"
    "2️⃣  <b>Set Title</b> → the fixed Telegraph title\n"
    "3️⃣  Tap <b>New Page</b>\n"
    "4️⃣  Send images <b>one by one</b>, each with its own link in the caption\n"
    "5️⃣  Tap <b>Build Page</b> → you get the Telegraph link\n"
    f"{LINE}\n"
    "• Images upload to ImageKit <b>while you send</b>, so building is instant.\n"
    "• Page order = the order you sent the images.\n"
    "• Each image gets <b>only its own link</b> right below it.\n"
    "• An image without a link in the caption is skipped.\n"
    "• Send as <b>File</b> (not compressed) to keep full quality.\n"
    "• Add several API keys: uploads rotate between them to avoid limits."
)


def keys_text():
    keys = CFG["ik_keys"]
    body = "\n".join(f"{i}.  <code>{mask(k)}</code>" for i, k in enumerate(keys, 1)) \
        if keys else "<i>No keys added yet.</i>"
    return (
        f"🔑 {fancy('IMAGEKIT KEYS')}\n{LINE}\n{body}\n{LINE}\n"
        "<i>Uploads rotate across all keys. If one key is rate-limited, "
        "the next one is used automatically.</i>"
    )


def keys_kb():
    return Kb([
        [Btn("➕ Add Key(s)", callback_data="key_add"),
         Btn("🗑 Remove Key", callback_data="key_delm")],
        [Btn("⬅ Back", callback_data="menu")],
    ])


# --------------------------------------------------------------------------- #
#  Session state (single owner -> one global session)
# --------------------------------------------------------------------------- #
S = {
    "active": False, "busy": False, "items": [], "skipped": 0,
    "chat_id": None, "panel_id": None, "ptask": None, "bot": None,
    "await": None, "hint_at": 0.0,
}


def reset_session():
    for it in S["items"]:
        t = it.get("task")
        if t and not t.done():
            t.cancel()
    pt = S["ptask"]
    if pt and not pt.done():
        pt.cancel()
    S.update(active=False, busy=False, items=[], skipped=0, panel_id=None, ptask=None)


def panel_text():
    items = S["items"]
    done = sum(1 for i in items if i["url"])
    fail = sum(1 for i in items if i["err"])
    lines = [
        f"📥 {fancy('COLLECTING')}", LINE,
        f"📝 <b>Title</b>  ▸  {escape(CFG['title'])}",
        f"🖼 <b>Images</b>  ▸  {len(items)}",
        f"☁️ <b>Uploaded</b>  ▸  {done}/{len(items)}",
    ]
    if fail:
        lines.append(f"❌ <b>Failed</b>  ▸  {fail}")
    if S["skipped"]:
        lines.append(f"⚠️ <b>Skipped (no link)</b>  ▸  {S['skipped']}")
    lines += [LINE, "<i>Send the next image with its link in the caption.\n"
                    "When finished, tap Build Page.</i>"]
    return "\n".join(lines)


def panel_kb():
    return Kb([[Btn("✅ Build Page", callback_data="build"),
                Btn("🗑 Cancel", callback_data="cancel")]])


async def safe_edit(msg, text, kb=None):
    try:
        await msg.edit_text(text, parse_mode=HTML, reply_markup=kb,
                            link_preview_options=NOPREV)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise


def schedule_panel():
    """Re-send the control panel at the bottom of the chat after a quiet moment."""
    if not S["active"] or S["busy"]:
        return
    pt = S["ptask"]
    if pt and not pt.done():
        pt.cancel()
    S["ptask"] = asyncio.create_task(_panel_job())


async def _panel_job():
    await asyncio.sleep(1.6)
    if not S["active"] or S["busy"]:
        return
    bot, chat, old = S["bot"], S["chat_id"], S["panel_id"]
    try:
        new = await bot.send_message(chat, panel_text(), parse_mode=HTML,
                                     reply_markup=panel_kb(),
                                     link_preview_options=NOPREV)
    except TelegramError as e:
        log.warning("panel send failed: %s", e)
        return
    S["panel_id"] = new.message_id
    if old:
        try:
            await bot.delete_message(chat, old)
        except TelegramError:
            pass


# --------------------------------------------------------------------------- #
#  ImageKit upload (multi-key rotation)
# --------------------------------------------------------------------------- #
_rr = 0
COOL = {}  # key -> unix time until which the key is "resting"


def pick_key():
    global _rr
    keys = CFG["ik_keys"]
    if not keys:
        return None
    now = time.time()
    for _ in range(len(keys)):
        k = keys[_rr % len(keys)]
        _rr += 1
        if COOL.get(k, 0) <= now:
            return k
    return min(keys, key=lambda k: COOL.get(k, 0))  # all resting: soonest to free


async def ik_upload(data, name):
    """Upload to ImageKit. Returns the direct image URL."""
    n = len(CFG["ik_keys"])
    if not n:
        raise RuntimeError("No ImageKit key added")
    last = "unknown error"
    for attempt in range(max(4, n * 2)):
        key = pick_key()
        if key is None:
            raise RuntimeError("No ImageKit key added")
        wait = COOL.get(key, 0) - time.time()
        if wait > 0:
            await asyncio.sleep(min(wait, 5))
        try:
            r = await HTTP.post(IKIT_URL, auth=(key, ""),
                                data={"fileName": name, "useUniqueFileName": "true"},
                                files={"file": (name, data)}, timeout=90)
            try:
                js = r.json()
            except ValueError:
                js = {}
            if r.status_code == 200 and js.get("url"):
                return js["url"]
            last = js.get("message") or f"HTTP {r.status_code}"
            if r.status_code == 429:
                COOL[key] = time.time() + 60
            elif r.status_code in (401, 403):
                COOL[key] = time.time() + 600
            else:
                COOL[key] = time.time() + 10
        except httpx.HTTPError as e:
            last = f"network error ({e.__class__.__name__})"
            COOL[key] = time.time() + 5
        await asyncio.sleep(0.4 * (attempt + 1))
    raise RuntimeError(last)


async def _job(bot, it):
    try:
        async with SEM:
            f = await bot.get_file(it["file_id"])
            data = bytes(await f.download_as_bytearray())
            it["url"] = await ik_upload(data, it["name"])
            it["err"] = None
    except Exception as e:
        it["url"], it["err"] = None, (str(e) or e.__class__.__name__)[:200]


def spawn(bot, it):
    it["url"], it["err"] = None, None
    t = asyncio.create_task(_job(bot, it))
    t.add_done_callback(lambda _t: schedule_panel())
    it["task"] = t


# --------------------------------------------------------------------------- #
#  Telegraph
# --------------------------------------------------------------------------- #
class TGError(Exception):
    pass


async def tgraph(method, payload):
    last = None
    for base in TELEGRAPH_APIS:
        try:
            r = await HTTP.post(f"{base}/{method}", json=payload, timeout=40)
            js = r.json()
        except (httpx.HTTPError, ValueError) as e:
            last = e
            continue
        if js.get("ok"):
            return js["result"], base
        raise TGError(js.get("error", "Telegraph error"))
    raise TGError(f"Telegraph unreachable: {last}")


async def ensure_tg_token():
    if CFG["telegraph_token"]:
        return
    res, _ = await tgraph("createAccount", {"short_name": "LinkBot"})
    CFG["telegraph_token"] = res["access_token"]
    save_cfg()


async def make_page(title, nodes):
    await ensure_tg_token()
    for attempt in (1, 2):
        try:
            res, base = await tgraph("createPage", {
                "access_token": CFG["telegraph_token"],
                "title": title, "content": nodes,
            })
            url = res["url"]
            if "graph.org" in base:
                url = url.replace("https://telegra.ph", "https://graph.org")
            return url
        except TGError as e:
            if "ACCESS_TOKEN_INVALID" in str(e) and attempt == 1:
                CFG["telegraph_token"] = ""
                await ensure_tg_token()
                continue
            raise


async def create_pages(title, good):
    """good = uploaded items in order. Layout: image, its link(s), next image..."""
    groups = []
    for it in good:
        g = [{"tag": "img", "attrs": {"src": it["url"]}}]
        for link in it["links"]:
            g.append({"tag": "p", "children": [
                {"tag": "a", "attrs": {"href": link}, "children": [link]}]})
        groups.append(g)
    parts, cur, size = [], [], 0
    for g in groups:  # Telegraph limit is 64 KB per page -> split if needed
        gs = len(json.dumps(g, ensure_ascii=False).encode("utf-8"))
        if cur and size + gs > 50000:
            parts.append(cur)
            cur, size = [], 0
        cur += g
        size += gs
    if cur:
        parts.append(cur)
    urls = []
    for n, nodes in enumerate(parts, 1):
        t = title if n == 1 else f"{title} (Part {n})"
        urls.append(await make_page(t[:256], nodes))
    return urls


# --------------------------------------------------------------------------- #
#  Build
# --------------------------------------------------------------------------- #
async def run_build(m, bot, skip_failed):
    S["busy"] = True
    S["panel_id"] = m.message_id
    pt = S["ptask"]
    if pt and not pt.done():
        pt.cancel()
    items = sorted(S["items"], key=lambda i: i["mid"])
    if not skip_failed:
        for it in items:
            if it["err"] and it["task"].done():
                spawn(bot, it)  # retry failed uploads
    try:
        await safe_edit(m, f"⏳ {fancy('WORKING')}\n{LINE}\n"
                           f"Finishing uploads for <b>{len(items)}</b> image(s)…")
        await asyncio.gather(*[it["task"] for it in items])
        bad = [n for n, it in enumerate(items, 1) if it["err"]]
        if bad and not skip_failed:
            S["busy"] = False
            first = next(it["err"] for it in items if it["err"])
            shown = ", ".join(f"#{n}" for n in bad[:15])
            await safe_edit(
                m,
                f"⚠️ {fancy('UPLOAD FAILED')}\n{LINE}\n"
                f"<b>{len(bad)}</b> image(s) failed: {shown}\n"
                f"<code>{escape(first)}</code>\n{LINE}\n"
                "Retry, or build the page without them.",
                Kb([[Btn("🔁 Retry", callback_data="build"),
                     Btn("⏭ Skip & Build", callback_data="skip")],
                    [Btn("🗑 Cancel", callback_data="cancel")]]))
            return
        good = [it for it in items if it["url"]]
        if not good:
            S["busy"] = False
            await safe_edit(m, "❌ No image could be uploaded.",
                            Kb([[Btn("🔁 Retry", callback_data="build"),
                                 Btn("🗑 Cancel", callback_data="cancel")]]))
            return
        await safe_edit(m, f"⏳ {fancy('WORKING')}\n{LINE}\nCreating Telegraph page…")
        urls = await create_pages(CFG["title"], good)
    except Exception as e:
        log.exception("build failed")
        S["busy"] = False
        await safe_edit(m, f"❌ <b>Build failed</b>\n<code>{escape(str(e)[:300])}</code>",
                        Kb([[Btn("🔁 Retry", callback_data="build"),
                             Btn("🗑 Cancel", callback_data="cancel")]]))
        return
    title = CFG["title"]
    CFG["pages_built"] += len(urls)
    save_cfg()
    reset_session()
    links = "\n".join(f"🔗 <code>{u}</code>" for u in urls)
    open_btns = [Btn("🔗 Open Page" if len(urls) == 1 else f"🔗 Part {i}", url=u)
                 for i, u in enumerate(urls, 1)]
    rows = [open_btns[i:i + 2] for i in range(0, len(open_btns), 2)]
    rows.append([Btn("➕ New Page", callback_data="new"), Btn("🏠 Menu", callback_data="menu")])
    await safe_edit(
        m,
        f"✅ {fancy('PAGE READY')}\n{LINE}\n"
        f"📝 {escape(title)}\n🖼 Images: <b>{len(good)}</b>\n\n{links}",
        Kb(rows))


# --------------------------------------------------------------------------- #
#  Handlers
# --------------------------------------------------------------------------- #
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    S["await"] = None
    await update.effective_message.reply_text(menu_text(), parse_mode=HTML,
                                              reply_markup=main_kb())


async def on_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q.from_user.id != CFG["owner_id"]:
        await q.answer("This bot is private.", show_alert=True)
        return
    d, m = q.data, q.message

    # checks that need an alert popup
    if d == "new":
        if not CFG["ik_keys"]:
            await q.answer("Add at least one ImageKit private key first.", show_alert=True)
            return
        if not CFG["title"]:
            await q.answer("Set the page title first.", show_alert=True)
            return
    if d in ("build", "skip"):
        if not S["active"] or not S["items"]:
            await q.answer("No images collected yet.", show_alert=True)
            return
        if S["busy"]:
            await q.answer("Already building, please wait…")
            return
    if d == "cancel" and S["busy"]:
        await q.answer("Building, please wait…", show_alert=True)
        return
    await q.answer()

    if d == "menu":
        S["await"] = None
        await safe_edit(m, menu_text(), main_kb())
    elif d == "help":
        await safe_edit(m, HELP_TEXT, Kb([[Btn("⬅ Back", callback_data="menu")]]))
    elif d == "new":
        reset_session()
        S.update(active=True, chat_id=m.chat_id, bot=ctx.bot, panel_id=m.message_id, **{"await": None})
        await safe_edit(m, panel_text(), panel_kb())
    elif d == "title":
        S["await"] = "title"
        cur = escape(CFG["title"]) if CFG["title"] else "<i>not set</i>"
        await safe_edit(m, f"📝 {fancy('SET TITLE')}\n{LINE}\nCurrent: <b>{cur}</b>\n\n"
                           "Send the new <b>fixed title</b> as a message 👇",
                        Kb([[Btn("✖ Cancel", callback_data="menu")]]))
    elif d == "keys":
        S["await"] = None
        await safe_edit(m, keys_text(), keys_kb())
    elif d == "key_add":
        S["await"] = "key"
        await safe_edit(m, f"➕ {fancy('ADD IMAGEKIT KEY')}\n{LINE}\n"
                           "Send your ImageKit <b>private key</b>(s) as a message.\n"
                           "Multiple keys: one per line.\n\n"
                           "Get it: ImageKit Dashboard → Developer options → Private key",
                        Kb([[Btn("✖ Cancel", callback_data="keys")]]))
    elif d == "key_delm":
        keys = CFG["ik_keys"]
        if not keys:
            await safe_edit(m, keys_text(), keys_kb())
            return
        rows = [[Btn(f"🗑 {i}  •  {mask(k)}", callback_data=f"key_del:{i - 1}")]
                for i, k in enumerate(keys, 1)]
        rows.append([Btn("⬅ Back", callback_data="keys")])
        await safe_edit(m, f"🗑 {fancy('REMOVE KEY')}\n{LINE}\nTap a key to remove it.", Kb(rows))
    elif d.startswith("key_del:"):
        i = int(d.split(":", 1)[1])
        if 0 <= i < len(CFG["ik_keys"]):
            CFG["ik_keys"].pop(i)
            save_cfg()
        await safe_edit(m, keys_text(), keys_kb())
    elif d == "build":
        await run_build(m, ctx.bot, False)
    elif d == "skip":
        await run_build(m, ctx.bot, True)
    elif d == "cancel":
        reset_session()
        await safe_edit(m, menu_text(), main_kb())


def extract_links(m):
    found = []
    for e in (m.caption_entities or []):
        if e.type == "text_link" and e.url:
            found.append(e.url)
    found += URL_RE.findall(m.caption or "")
    out, seen = [], set()
    for u in found:
        u = u.rstrip(".,;:!?)]}>'\"")
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


async def on_image(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    if not S["active"]:
        if time.time() - S["hint_at"] > 6:
            S["hint_at"] = time.time()
            await m.reply_text("Tap <b>➕ New Page</b> first 👇", parse_mode=HTML,
                               reply_markup=Kb([[Btn("➕  New Page", callback_data="new")]]))
        return
    if S["busy"]:
        await m.reply_text("⏳ Building the page, wait a moment…")
        return
    links = extract_links(m)
    if not links:
        S["skipped"] += 1
        schedule_panel()
        return
    if m.photo:
        file_id, name = m.photo[-1].file_id, f"{m.message_id}.jpg"
    else:
        file_id = m.document.file_id
        name = m.document.file_name or f"{m.message_id}.png"
    it = {"mid": m.message_id, "links": links, "file_id": file_id, "name": name,
          "url": None, "err": None, "task": None}
    S["items"].append(it)
    S["bot"] = ctx.bot
    spawn(ctx.bot, it)
    schedule_panel()


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    text = (m.text or "").strip()
    a = S["await"]
    if a == "title":
        S["await"] = None
        CFG["title"] = text[:256]
        save_cfg()
        await m.reply_text(f"✅ Title saved:\n<b>{escape(CFG['title'])}</b>", parse_mode=HTML)
        await m.reply_text(menu_text(), parse_mode=HTML, reply_markup=main_kb())
        return
    if a == "key":
        S["await"] = None
        added = bad = dupe = 0
        for tok in re.split(r"[\s,]+", text):
            if not tok:
                continue
            if not KEY_RE.match(tok):
                bad += 1
            elif tok in CFG["ik_keys"]:
                dupe += 1
            else:
                CFG["ik_keys"].append(tok)
                added += 1
        save_cfg()
        try:
            await m.delete()  # keep keys out of the chat history
        except TelegramError:
            pass
        note = f"✅ Added <b>{added}</b> key(s)"
        if dupe:
            note += f"  •  duplicates: {dupe}"
        if bad:
            note += f"  •  invalid: {bad}"
        await ctx.bot.send_message(m.chat_id, f"{note}\n\n{keys_text()}",
                                   parse_mode=HTML, reply_markup=keys_kb())
        return
    if S["active"]:
        return  # collecting: ignore stray text
    await m.reply_text(menu_text(), parse_mode=HTML, reply_markup=main_kb())


async def on_stranger(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text("⛔ This bot is private.")


async def on_error(update, ctx: ContextTypes.DEFAULT_TYPE):
    log.error("Unhandled error", exc_info=ctx.error)


async def post_init(app):
    global HTTP, SEM
    HTTP = httpx.AsyncClient(timeout=90, limits=httpx.Limits(max_connections=30))
    SEM = asyncio.Semaphore(6)
    await app.bot.set_my_commands([BotCommand("start", "Open the menu")])
    me = await app.bot.get_me()
    log.info("Running as @%s  (owner %s)", me.username, CFG["owner_id"])


async def post_shutdown(app):
    if HTTP:
        await HTTP.aclose()


def main():
    load_cfg()
    if "--reset" in sys.argv or not CFG["bot_token"] or not CFG["owner_id"]:
        wizard()
    app = (Application.builder().token(CFG["bot_token"])
           .concurrent_updates(True)
           .post_init(post_init).post_shutdown(post_shutdown).build())
    owner = filters.User(user_id=int(CFG["owner_id"]))
    app.add_handler(CommandHandler(["start", "menu"], cmd_start, filters=owner))
    app.add_handler(CallbackQueryHandler(on_cb))
    app.add_handler(MessageHandler((filters.PHOTO | filters.Document.IMAGE) & owner, on_image))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & owner, on_text))
    app.add_handler(MessageHandler(filters.ALL & ~owner & filters.ChatType.PRIVATE, on_stranger))
    app.add_error_handler(on_error)
    app.run_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
