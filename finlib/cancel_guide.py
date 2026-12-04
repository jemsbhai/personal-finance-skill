"""How to cancel (or lower) each recurring charge.

Steps marked with a source come from that company's own help page (checked Dec 2026).
Menus change, so treat every entry as a starting point. Nothing here cancels anything.
"""
from __future__ import annotations

import os
import re
from datetime import date
from pathlib import Path

PAYPAL_URL = "https://www.paypal.com/myaccount/autopay/"
PAYPAL_HOW = ("It's billed through PayPal, so you can also stop it there: PayPal → Settings → Payments → "
              "Automatic payments → pick the merchant → Cancel.")
FALLBACK = ("Sign in on the company's website and look under Account → Billing or Subscription. "
            "If you can't find a way to cancel, call the number on the card that's charged and ask them to block the merchant.")

# (pattern on the recurring-charge key, type, how, url, source)
# type: sub = subscription you can cancel · usage = pay for what you use · bill = a bill you can only lower
_GUIDE: list[tuple[str, str, str, str | None, str | None]] = [
    # ---- bills
    (r"^rent", "bill", "Your rent. Listed so it shows on the calendar.", None, None),
    (r"^water", "bill", "Your water bill. Listed so it shows on the calendar.", None, None),
    (r"^at-t", "bill", "AT&T wireless. To lower it, sign in to myAT&T and compare plans, or ask them for a cheaper plan.", "https://www.att.com/my/", None),
    (r"^geico", "bill", "Car insurance. Keep coverage in place; comparing quotes or raising the deductible can lower it.", "https://www.geico.com/", None),
    (r"^(t-mobile|tello|verizon|mint|cricket|visible)", "bill", "Phone service. Sign in to the carrier's account page to change or end the plan.", None, None),
    (r"^klarna", "sub", "Buy now, pay later. The Klarna app → Payments shows anything still scheduled.", "https://app.klarna.com/", None),
    # ---- subscriptions
    (r"^netflix", "sub", "Netflix → Account → Cancel Membership. It keeps working until the end of the month you've paid for.", "https://www.netflix.com/cancelplan", None),
    (r"^google-one", "sub", "Google One → Settings → Cancel membership → confirm. You keep the storage until the billing period ends.",
     "https://one.google.com/settings", "https://support.google.com/googleone/answer/9056360"),
    (r"^google-workspace", "sub", "Business email and Drive. admin.google.com → Billing → Subscriptions. Removing users you don't need lowers the bill. Cancelling the whole subscription deletes those mailboxes, so export first.",
     "https://admin.google.com/ac/billing/subscriptions", None),
    (r"^google-play", "sub", "play.google.com → profile → Payments & subscriptions → Subscriptions → Cancel.", "https://play.google.com/store/account/subscriptions", None),
    (r"^google-cloud", "usage", "Google Cloud bills for what's running. Shut down projects you don't need in the Cloud console, then check Billing.", "https://console.cloud.google.com/billing", None),
    (r"^claude", "sub", "claude.ai → Settings → Billing → Cancel plan, or switch to a cheaper plan there. Smaller 'Anthropic' charges look like API credits or extra usage: check console.anthropic.com → Billing and turn off auto-reload.",
     "https://claude.ai/settings/billing", None),
    (r"^chatgpt", "sub", "chatgpt.com → your profile → Settings → Subscription → Manage → Cancel subscription.", "https://chatgpt.com/", None),
    (r"^vercel", "sub", "vercel.com → your team → Settings → Billing. Switch the team to Hobby (free) or remove paid seats and add-ons.", "https://vercel.com/dashboard", None),
    (r"^envato", "sub", "Sign in at Envato Elements → click your name (bottom left) → My Account → Manage subscription → Cancel subscription. You keep access until the next payment date.",
     "https://elements.envato.com/", "https://help.elements.envato.com/hc/en-us/articles/360000621563"),
    (r"^capcut", "sub", "capcut.com → your profile → Subscription (or your plan) → Cancel / turn off auto-renewal, at least 24 hours before it renews. If there's no cancel option, you subscribed in the iPhone app: Settings → your name → Subscriptions.",
     "https://www.capcut.com/", "https://www.capcut.com/help/cancel-subscription"),
    (r"^runway", "sub", "Runway billing page → Cancel plan → Continue to cancel plan. You keep paid features until the end of the billing cycle.",
     "https://app.runwayml.com/settings/billing", "https://help.runwayml.com/hc/en-us/articles/21668396605971-How-do-I-cancel-my-plan"),
    (r"^uber-one", "sub", "Uber app → Account → Uber One → Manage membership → End membership.", None, None),
    (r"^microsoft", "sub", "account.microsoft.com → Services & subscriptions → Manage → Cancel subscription (or turn off recurring billing).", "https://account.microsoft.com/services", None),
    (r"^private-internet-access", "sub", "Log in to the PIA Client Control Panel → under Next Billing choose Turn off auto-renewal → confirm. It ends when the paid term ends.",
     "https://www.privateinternetaccess.com/account/client-sign-in", "https://helpdesk.privateinternetaccess.com/hc/en-us/articles/46565550505627-How-Do-I-Cancel-My-Subscription"),
    (r"^(amazon-prime|prime-video)", "sub", "amazon.com → Account → Memberships & Subscriptions → Manage → End membership.", "https://www.amazon.com/yourmembershipsandsubscriptions", None),
    (r"^apple-app-store", "sub", "These are App Store or iCloud subscriptions. iPhone: Settings → your name → Subscriptions. To see what each charge was for: reportaproblem.apple.com.", "https://reportaproblem.apple.com/", None),
    (r"^adobe", "sub", "account.adobe.com → Plans → Manage plan → Cancel your plan. Annual plans paid monthly can charge an early-termination fee.", "https://account.adobe.com/plans", None),
    (r"^github", "sub", "github.com → Settings → Billing and plans. Cancel Copilot or downgrade paid plans there.", "https://github.com/settings/billing", None),
    (r"^la-fitness", "sub", "LA Fitness → My LA Fitness → Account → Cancel membership (online form), or cancel at the club.", "https://www.lafitness.com/", None),
    (r"^elevenlabs", "sub", "elevenlabs.io → My Account → Subscription → Cancel subscription.", "https://elevenlabs.io/app/subscription", None),
    (r"^perplexity", "sub", "perplexity.ai → Settings → Account → Subscription → Manage → Cancel.", "https://www.perplexity.ai/settings/account", None),
    (r"^cursor", "sub", "cursor.com → Settings → Manage subscription → Cancel plan.", "https://cursor.com/settings", None),
    (r"^heygen", "sub", "HeyGen → your profile → Subscriptions & API → Manage → Cancel.", "https://app.heygen.com/", None),
    (r"^midjourney", "sub", "midjourney.com/account → Manage subscription → Cancel plan.", "https://www.midjourney.com/account", None),
    (r"^hostinger", "sub", "hPanel → Billing → Subscriptions → turn off auto-renewal.", "https://hpanel.hostinger.com/billing/subscriptions", None),
    (r"^oura", "sub", "membership.ouraring.com → Manage membership → Cancel.", "https://membership.ouraring.com/", None),
    (r"^lucid", "sub", "lucid.app → Account settings → Subscription → downgrade to Free.", "https://lucid.app/", None),
    (r"^jetbrains", "sub", "account.jetbrains.com → Subscriptions → turn off auto-renewal.", "https://account.jetbrains.com/", None),
    # ---- pay for what you use
    (r"^digitalocean", "usage", "DigitalOcean bills for what's running, so there's no cancel button. Destroy the droplets, databases and volumes you don't need, then check Billing.",
     "https://cloud.digitalocean.com/account/billing", None),
    (r"^godaddy", "usage", "Domain and hosting renewals. Open your products and turn off auto-renew for the ones you don't need.", "https://account.godaddy.com/subscriptions", None),
    (r"^(hetzner|twilio|replicate|cloudflare)", "usage", "Pay-as-you-go: it charges for what you use or top up. Delete resources you don't need and turn off automatic top-ups in Billing.", None, None),
]
_COMPILED = [(re.compile(p), t, how, url, src) for p, t, how, url, src in _GUIDE]


def lookup(key: str, via_paypal: bool = False) -> dict:
    """Return {type, how, url, source, known} for a recurring-charge key such as 'netflix' or 'godaddy|999'."""
    base = key.split("|")[0]
    for rx, kind, how, url, src in _COMPILED:
        if rx.search(base):
            out = {"type": kind, "how": how, "url": url, "source": src, "known": True}
            break
    else:
        out = {"type": "sub", "how": FALLBACK, "url": None, "source": None, "known": False}
    if via_paypal and kind_ok(out) and PAYPAL_URL != out["url"]:
        out["how"] += " " + PAYPAL_HOW
        out["paypal_url"] = PAYPAL_URL
        out["url"] = out["url"] or PAYPAL_URL
    return out


def kind_ok(entry: dict) -> bool:
    return entry["type"] != "bill"


def _money(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def write_report(data: dict, path: Path, seen: dict | None = None) -> Path:
    """Write every recurring charge and how to cancel it as a Markdown file."""
    names = {a["id"]: a["name"] for a in data["accounts"]}
    streams = data["recurring"]

    def row(s):
        c = s["cancel"]
        link = f" [Open]({c['url']})" if c.get("url") else ""
        amount = ("~" if s["variable"] else "") + _money(s["typical_cents"])
        return (f"| {s['name']} | {amount} {s['cadence'].lower()} | {_money(s['per_year_cents'])} | "
                f"{', '.join(names.get(a, a) for a in s['accounts'])} | {s['last_date']} | {c['how']}{link} |")

    head = "| Charge | Amount | Per year | Charged to | Last charged | How to cancel or lower |\n|---|---|---|---|---|---|"
    live = [s for s in streams if not s["stopped"] and not s["possible"] and s["status"] not in ("canceled", "ignore")]
    subs = [s for s in live if s["cancel"]["type"] != "bill"]
    bills = [s for s in live if s["cancel"]["type"] == "bill"]
    out = [f"# Recurring charges and how to cancel them", "",
           f"Made {date.today():%b} {date.today().day}, {date.today().year} from your statements ({data['range']['from']} to {data['range']['to']}). "
           "Amounts are the latest charge. Steps come from each company's help pages where they could be checked; menus change, so treat them as a starting point. "
           "Nothing has been cancelled.", "",
           f"## Subscriptions and services: {len(subs)} charges, {_money(sum(s['per_month_cents'] for s in subs))} a month", "", head]
    out += [row(s) for s in sorted(subs, key=lambda s: -s["per_year_cents"])]
    out += ["", f"## Bills: {len(bills)} charges, {_money(sum(s['per_month_cents'] for s in bills))} a month", "",
            "You can't cancel these, but some can be lowered.", "", head]
    out += [row(s) for s in sorted(bills, key=lambda s: -s["per_year_cents"])]
    if seen and seen.get("amazon"):
        out += ["", "## On Amazon's subscriptions page", "",
                "These bill through your Amazon account, so they don't show up by name on your statements.", "",
                "| Subscription | Price | Renews | How to cancel |", "|---|---|---|---|"]
        out += [f"| {x['name']} | ${x['price']:,.2f} {x['cadence']} | {x['renews']} | amazon.com → Account → Memberships & Subscriptions → Manage → Cancel. "
                "[Open](https://www.amazon.com/yourmembershipsandsubscriptions) |" for x in seen["amazon"]]
    once = [s for s in streams if s["possible"] and s["status"] not in ("canceled", "ignore")]
    if once:
        out += ["", "## Seen once or twice: may renew", "", "Subscription-type charges with too little history to be sure. Yearly ones come back around the same date.", "", head]
        out += [row(s) for s in sorted(once, key=lambda s: -s["typical_cents"])]
    stopped = [s for s in streams if s["stopped"]]
    if stopped:
        out += ["", "## Stopped on the accounts in this folder", "",
                "These stopped charging the accounts in this folder. If you still use one of them, it's being billed somewhere this dashboard can't see "
                "(another card or a payment app, for example), so check before assuming it's cancelled.", "", head]
        out += [row(s) for s in sorted(stopped, key=lambda s: s["last_date"], reverse=True)]
    sources = sorted({s["cancel"]["source"] for s in streams if s["cancel"].get("source")})
    if sources:
        out += ["", "## Sources for the cancel steps", ""] + [f"- {u}" for u in sources]
    os.makedirs(path.parent, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return path
