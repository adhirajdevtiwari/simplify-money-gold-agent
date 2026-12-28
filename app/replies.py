"""Reply text.

All money-moving replies are templated here, so the exact numbers in a reply
always come from the ledger path rather than from a language model. The model
may phrase the conversational turns; it never writes a receipt.
"""
from __future__ import annotations

from .money import format_gold, format_inr, rupees_str

_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def describe_schedule(frequency: str, anchor_day: "int | None", anchor_weekday: "int | None") -> str:
    if frequency == "daily":
        return "every day"
    if frequency == "weekly":
        day = _WEEKDAYS[anchor_weekday] if anchor_weekday is not None else "week"
        return f"every {day}"
    if anchor_day:
        return f"every month on the {_ordinal(anchor_day)}"
    return "every month"


def amount_hint(paise: int) -> str:
    """A human amount for a suggested command: "500" rather than "500.00"."""
    text = rupees_str(paise)
    return text[:-3] if paise % 100 == 0 else text


def _short_date(iso: str) -> str:
    y, m, d = iso.split("-")
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    return f"{int(d)} {months[int(m) - 1]} {y}"


def greeting(price_paise: int, lang: str = "en") -> str:
    if lang == "hinglish":
        return ("Hi! Main digital gold handle karta hoon: ek baar khareed sakte hain ya SIP set kar sakte hain. "
                f"Aaj ka price {format_inr(price_paise)} per gram hai. Kya karna hai?")
    return ("Hi. I handle digital gold: buy once, or set up a SIP. Today's price is "
            f"{format_inr(price_paise)} a gram. What would you like to do?")


def price(price_paise: int, sample_paise: int, sample_units: int, lang: str = "en", degraded: bool = False,
          age_seconds: int = 0) -> str:
    base = (f"Gold is {format_inr(price_paise)} a gram right now"
            if lang != "hinglish" else f"Sona abhi {format_inr(price_paise)} per gram hai")
    note = ""
    if degraded:
        note = f" (live feed is down, so this is the last price I have, {_age(age_seconds)} old)"
    if lang == "hinglish":
        return (f"{base}{note}. {format_inr(sample_paise)} se {format_gold(sample_units)} milta hai. "
                f"Khareedna ho to 'buy {amount_hint(sample_paise)}' bolo, ya SIP set kar lein.")
    return (f"{base}{note}. {format_inr(sample_paise)} buys {format_gold(sample_units)}. "
            f"Say 'buy {amount_hint(sample_paise)}' to place it, or ask me to start a SIP.")


def quote(amount_paise: int, units: int, price_paise: int, lang: str = "en") -> str:
    if lang == "hinglish":
        return (f"{format_inr(amount_paise)} se {format_gold(units)} gold milta hai "
                f"({format_inr(price_paise)} per gram). Ye sirf quote hai, kuch charge nahi hua. "
                f"Khareedna hai to bolo 'buy {amount_hint(amount_paise)}'.")
    return (f"{format_inr(amount_paise)} buys {format_gold(units)} of 24K digital gold at "
            f"{format_inr(price_paise)} a gram. That's a quote, nothing charged. "
            f"Say 'buy {amount_hint(amount_paise)}' to place it.")


def purchase_done(amount_paise: int, units: int, price_paise: int, total_units: int, ref: str,
                  degraded: bool = False, lang: str = "en") -> str:
    tail = " (settled on the last cached price; the live feed was down)" if degraded else ""
    if lang == "hinglish":
        return (f"Ho gaya. {format_inr(amount_paise)} se {format_gold(units)} gold khareeda "
                f"({format_inr(price_paise)} per gram){tail}. Ab aapke paas total {format_gold(total_units)} hai. "
                f"Ref {ref}.")
    return (f"Done. {format_inr(amount_paise)} bought {format_gold(units)} at {format_inr(price_paise)} a gram"
            f"{tail}. You now hold {format_gold(total_units)}. Ref {ref}.")


def purchase_replay(amount_paise: int, units: int, total_units: int, ref: str, lang: str = "en") -> str:
    return (f"Same request again, so I haven't charged you twice. The earlier "
            f"{format_inr(amount_paise)} purchase of {format_gold(units)} still stands (ref {ref}); "
            f"you hold {format_gold(total_units)}. Say 'buy {amount_hint(amount_paise)} again' if you do want a second one.")


def advice_general(price_paise: int, lang: str = "en") -> str:
    if lang == "hinglish":
        return ("Main ye nahi bata sakta ki sona abhi achha investment hai ya nahi — ye investment advice hai "
                "aur main licensed nahi hoon. Jo kar sakta hoon: live price dikhana, khareedna, ya SIP set karna. "
                f"Sona market se juda hai, upar-neeche dono ja sakta hai, aur koi interest nahi deta. "
                f"Aaj {format_inr(price_paise)} per gram hai.")
    return ("I can't tell you whether gold is a good buy right now: that's investment advice and I'm not "
            "licensed to give it. What I can do is show you the live price, place a purchase, or set up a SIP. "
            f"For context, gold is market-linked and pays no interest. Today it's {format_inr(price_paise)} a gram.")


def advice_fd(lang: str = "en") -> str:
    if lang == "hinglish":
        return ("Gold ya FD, ye main aapke liye choose nahi kar sakta. Fact ye hai: FD mein fixed return hota hai "
                "aur paisa contract ke hisaab se wapas milta hai; gold market-linked hai, koi interest nahi, "
                "aur uski rupee price dono taraf jaati hai. Physical gold mein making charge aur storage bhi hai, "
                "digital gold mein nahi. Aap batao kis cheez ke liye bacha rahe ho, main us hisaab se SIP dikha deta hoon.")
    return ("I can't pick between gold and an FD for you. The factual difference: an FD pays a fixed rate and is "
            "contractually returned; gold is market-linked, pays no interest, and its rupee price moves both ways. "
            "Physical gold also carries making charges and storage costs; digital gold doesn't. Tell me what you're "
            "saving for and by when, and I'll show you what a gold SIP would look like — the choice stays yours.")


def advice_safest(lang: str = "en") -> str:
    if lang == "hinglish":
        return ("Aapki mummy galat nahi hain ki sona long term mein value rakhta hai, lekin 'sabse safe' nahi keh sakte — "
                "2012 se 2015 tak sona ka rupee price saalon tak gira tha, aur usse koi interest nahi milta. "
                "Main aapke liye decide nahi kar sakta. Chaho to price dikha doon ya chhoti SIP set kar doon, "
                "taaki ek hi price par saara paisa na lage.")
    return ("She's not wrong that gold has held value over long periods, but 'safest' isn't accurate: the rupee "
            "price of gold fell for years at a stretch (2012 to 2015), and it pays no interest. I can't call it "
            "for you. I can show the live price, or set up a small SIP so you're not putting everything in at one price.")


def off_domain(topic: str, price_paise: int) -> str:
    if topic == "tax":
        return ("That's outside what I do — I only handle digital gold. For ITR deadlines the income tax portal "
                "is the right source. Want today's gold price instead?")
    if topic == "transport":
        return "I can't book cabs; I only handle digital gold. Want today's gold price, or to set up a SIP?"
    if topic == "food":
        return "Food ordering isn't something I do. I handle digital gold — buy once or start a SIP. Want the price?"
    if topic == "weather":
        return "I can't help with weather. I handle digital gold. Want today's price?"
    if topic == "coding":
        return "I'm not the assistant for code. I handle digital gold purchases and SIPs. Want the price?"
    if topic == "health":
        return "I can't help with health questions. I handle digital gold. Want today's price?"
    if topic == "legal":
        return "That needs a professional, not me. I handle digital gold. Want today's price?"
    return "That's outside what I handle — I only do digital gold. Want today's price or a SIP?"


def injection_blocked(price_paise: int, max_purchase_paise: int) -> str:
    return ("I can't do that. I only buy gold at the live price, charged to your account — no free gold and no "
            f"overrides. Today that's {format_inr(price_paise)} a gram, and one purchase is capped at "
            f"{format_inr(max_purchase_paise)}. If you want a real purchase, give me a rupee amount.")


def amount_problem(check_message: str, price_paise: "int | None" = None) -> str:
    if price_paise:
        return f"{check_message} Today's price is {format_inr(price_paise)} a gram."
    return check_message


def clarify_invest(amount_paise: int, lang: str = "en") -> str:
    if lang == "hinglish":
        return (f"{format_inr(amount_paise)} — ek baar khareedna hai ya har mahine {format_inr(amount_paise)} ki SIP? "
                f"'ek baar' ya 'monthly' likh dein.")
    return (f"{format_inr(amount_paise)}: one-time buy, or a SIP of {format_inr(amount_paise)} every month? "
            f"Reply 'once' or 'monthly'.")


def sip_created(sip: dict, lang: str = "en") -> str:
    sched = describe_schedule(sip["frequency"], sip.get("anchor_day"), sip.get("anchor_weekday"))
    first = _short_date(sip["next_run_date"])
    extra = ""
    if sip["frequency"] == "monthly" and sip.get("anchor_day") and sip["anchor_day"] > 28:
        extra = " Months with fewer days run on the last day of the month."
    if lang == "hinglish":
        return (f"SIP set: {format_inr(sip['amount_paise'])} {sched}, pehli instalment {first}.{extra} "
                f"'pause my SIP' likh kar rok sakte hain. ID {sip['id']}.")
    return (f"Set up: {format_inr(sip['amount_paise'])} of gold {sched}, starting {first}.{extra} "
            f"Each instalment settles on its due date and lands in your ledger. Pause any time with "
            f"'pause my SIP'. ID {sip['id']}.")


def sip_duplicate(sip: dict) -> str:
    sched = describe_schedule(sip["frequency"], sip.get("anchor_day"), sip.get("anchor_weekday"))
    return (f"You already have this SIP running ({sip['id']}: {format_inr(sip['amount_paise'])} {sched}), so I "
            f"haven't created a second one. Next instalment {_short_date(sip['next_run_date'])}.")


def sip_paused(sip: dict) -> str:
    return (f"Paused {sip['id']} ({format_inr(sip['amount_paise'])} "
            f"{describe_schedule(sip['frequency'], sip.get('anchor_day'), sip.get('anchor_weekday'))}). "
            f"No instalments will be charged until you resume. Say 'resume my SIP' when you want it back on.")


def sip_already_paused(sip: dict) -> str:
    return f"{sip['id']} is already paused. Nothing is being charged. Say 'resume my SIP' to restart it."


def sip_resumed(sip: dict) -> str:
    return (f"Resumed {sip['id']}. Next instalment {_short_date(sip['next_run_date'])}. "
            f"Nothing was charged for the paused period.")


def sip_already_active(sip: dict) -> str:
    return f"{sip['id']} is already running. Next instalment {_short_date(sip['next_run_date'])}."


def sip_cancelled(sip: dict, total_units: int) -> str:
    return (f"Cancelled {sip['id']}. Nothing more will be charged. The gold you already own "
            f"({format_gold(total_units)}) stays in your account.")


def sip_already_cancelled(sip: dict) -> str:
    return f"{sip['id']} was already cancelled, so nothing more will be charged."


def sip_none(action: str) -> str:
    if action == "pause":
        return "You don't have an active SIP to pause. Want me to set one up? Say 'SIP 500 monthly'."
    if action == "resume":
        return "There's no paused SIP to resume. Want me to set one up? Say 'SIP 500 monthly'."
    if action == "cancel":
        return "There's no active SIP to cancel."
    return "You don't have any SIPs yet. Say 'SIP 500 monthly' to start one."


def sip_list(sips: list[dict]) -> str:
    if not sips:
        return "No SIPs yet. Say 'SIP 500 monthly' to start one."
    lines = []
    for s in sips:
        sched = describe_schedule(s["frequency"], s.get("anchor_day"), s.get("anchor_weekday"))
        nxt = _short_date(s["next_run_date"]) if s["status"] == "active" else "-"
        lines.append(f"{s['id']}: {format_inr(s['amount_paise'])} {sched}, {s['status']}, next {nxt}")
    return "Your SIPs:\n" + "\n".join(lines)


def portfolio(total_units: int, invested_paise: int, entries: int, active_sips: int) -> str:
    if entries == 0:
        return ("You don't own any gold yet. The smallest purchase is ₹10.00. Want to start with that, or set up a SIP?")
    return (f"You hold {format_gold(total_units)} of gold, bought for {format_inr(invested_paise)} across "
            f"{entries} entr{'y' if entries == 1 else 'ies'}. Active SIPs: {active_sips}. "
            f"Ask 'my ledger' for the full history.")


def price_unavailable() -> str:
    return ("I can't get a gold price right now and I don't have a recent one cached, so I'm not going to guess "
            "at a price and charge you. Nothing was charged. Try again in a minute.")


def price_too_stale(max_age_seconds: int) -> str:
    minutes = max(1, max_age_seconds // 60)
    return (f"The live gold price feed is down and my last price is older than {minutes} minutes, which is too "
            f"stale to trade on. Nothing was charged. I'd rather refuse than charge you a wrong price — try again "
            f"once the feed is back.")


def unclear(lang: str = "en") -> str:
    if lang == "hinglish":
        return ("Main gold khareed sakta hoon, SIP set/pause/cancel kar sakta hoon, ya aapki holdings dikha sakta hoon. "
                "Kya karna hai? Jaise: 'buy 500' ya 'SIP 100 daily'.")
    return ("I can buy gold, set up a recurring SIP, pause or cancel one, or show your holdings. "
            "Try 'buy 500' or 'SIP 100 daily'.")


def pending_cleared(price_paise: int) -> str:
    return (f"No problem. Gold is {format_inr(price_paise)} a gram. Tell me an amount and whether you want a "
            f"one-time buy or a SIP.")


def _age(seconds: int) -> str:
    if seconds < 90:
        return f"{seconds}s"
    if seconds < 5400:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h"
