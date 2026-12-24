"""Automated notices: which ones the owner must hear about, and which only tell them something.

Two rules, applied in policy.plan_email:

- A notice of a kind the owner must hear about is left for them. With the built-in rules alone it is never
  just filed. With a model, a notice the model reads as routine information (a deposit received, an expense
  approved) may be filed, but never one that touches account security, something only they can do or a
  failure that names them, and never one in which code found a warning sign (policy.model_says_routine). The kinds
  (MUST_TELL): something of theirs to do (assigned to them, a signature, an approval), a time of theirs
  (their interview or appointment confirmed or moved), account security (a new sign-in, a password or
  two-step change, unusual activity), money (an offer, pay, a bill or invoice, a failed payment, a
  refund), their job search (an application's status, an interview), a delivery that needs them, an order they sold and must
  send, and a failure or alert that names them. Missing one costs more than seeing one too many.
- A notice that plainly asks nothing of you (a receipt, shipped, a sale, a newsletter, a social alert:
  NOTHING_TO_DO) is filed and listed in the daily digest, even when the classifier thought it needed you.
- Any other notice is a guess. With a model, its reading decides (information is filed, anything else is
  left for you); with the built-in rules alone it is left for you. When unsure, tell the owner.

Both are general rules about kinds of mail, never about a sender, a subject or a domain."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .models import Email

if TYPE_CHECKING:
    from .signals import Signals

AUTOMATED_SENDER = re.compile(
    r"(?i)^(no-?reply|do-?not-?reply|donotreply|notifications?|notify|alerts?|news(letter)?|marketing|promo(tions)?|"
    r"deals|offers|updates?|digest|mailer(-daemon)?|bounces?|orders?|receipts?|billing|invoices?|shipping|delivery|"
    r"accounts?|statements?|reminders?|calendar|scheduling|ci|builds?|bots?|automation|jenkins|deploy(ments?)?)([+._-][^@]*)?@")
# ci@, build@ and bot@ are machines that report on their own runs, never a person asking you something.
# Not info@, hello@, team@ or support@: a school, a landlord or a small firm writes from those, and their
# notices go through the classifier like any person's email.

_TIME_OF_YOURS = r"(interview|appointment|meeting|call|round|session|visit|reservation|booking|screening)"
_CHANGED = r"(confirmed|scheduled|rescheduled|booked|moved|changed|cancel+ed|reminder|upcoming)"

# Each kind below is a reason the owner must hear about a notice, even an automated one. Missing one
# costs more than one reminder too many, so they are broad on purpose. Each is a kind of mail, never a sender.
MUST_TELL = {
    "your action": re.compile(
        r"(?i)\bassigned (it |this )?to you\b|\byou (have been|were|'ve been) (assigned|added as|requested|tagged|mentioned)\b"
        r"|\b(requests?|requested|awaiting|waiting (for|on)|needs?|requires?) your (review|approval|signature|response|"
        r"reply|action|input|confirmation|decision|payment)\b"
        r"|\b(ready|waiting) for your (signature|review|approval)\b|\baction (is )?(required|needed)\b"
        r"|\bplease (sign|pay|review|approve|confirm|respond|reply|complete|submit|verify)\b"),
    "your time": re.compile(
        rf"(?i)\b{_TIME_OF_YOURS}\b[^.\n]{{0,80}}\b{_CHANGED}\b|\b{_CHANGED}\b[^.\n]{{0,80}}\b{_TIME_OF_YOURS}\b"),
    "account security": re.compile(
        r"(?i)\bnew (sign[- ]?in|log[- ]?in|device)\b|\b(sign[- ]?in|log[- ]?in) (attempt|alert|from)\b"
        r"|\b(unusual|suspicious|unrecognized|unrecogni[sz]ed) (activity|sign[- ]?in|log[- ]?in|access|attempt)\b"
        r"|\bpassword (was |has been )?(changed|reset|updated)\b|\b(two[- ]?(step|factor)|2fa|2-step|mfa)\b"
        r"[^.\n]{0,40}\b(on|off|enabled|disabled|turned|changed|removed|added)\b|\bsecurity (alert|notice|warning)\b"),
    "money": re.compile(
        r"(?i)\b(your|job|an?) offer( letter)?\b(?! (ends|expires|code|inside))|\boffer (letter|from|details)\b"
        r"|\b(salary|payroll|paycheck|pay ?stub|compensation)\b"
        r"|\b(payment|bill|invoice|rent|balance|amount) (is |was )?(now )?(due|overdue|past due)\b|\bdue (on|by)\b"
        r"|\b(your|new|an|the|attached) (bill|invoice)\b|\binvoice\s*(#|no\b|number|for|from)|\bpayment (failed|declined|unsuccessful|did not go through|was not processed)\b"
        r"|\b(card|charge) (was )?declined\b|\brefund(s)? (has been |was |is )?(issued|processed|approved|denied|sent|on (its|the) way)\b"
        r"|\b(your|a|the) refund (of|for|request)\b|\brefunded\b"),
    "job search": re.compile(
        r"(?i)\byour application\b|\bapplication (status|update|received|for)\b|\bupdate on your (application|candidacy)\b"
        r"|\b(next steps|moving forward) (in|with) (the|your) (process|application)\b"
        r"|\binterview (invitation|invite|request|scheduled|confirmed|slot|availability)\b"),
    "delivery problem": re.compile(
        r"(?i)\bdelivery (attempt )?(failed|unsuccessful|exception|problem|issue)\b|\b(unable|could not|couldn't) (to )?deliver\b"
        r"|\bmissed delivery\b|\b(held|waiting) (at|for) (the )?(depot|customs|pickup)\b|\bcustoms (fee|duty|charge)s?\b"
        r"|\b(reschedule|arrange) (a |your )?(re)?delivery\b|\breturn(ed)? to sender\b|\baddress (issue|problem|incomplete)\b"),
    "school day change": re.compile(
        r"(?i)\bno school\b|\b(early|minimum[- ]day) dismissal\b|\bminimum days?\b|\bschool (is |will be )?closed\b"
        r"|\bschool clos(ure|ing)s?\b|\bdismissal (is |will be )?at \d"),
    # You sold something and must send it: a marketplace or shop telling a seller about a new order.
    "an order to fulfil": re.compile(
        r"(?i)\byou (have|'ve got|got) (a |\d+ )?new orders?\b|\bnew order received\b|\byou (made|have) a (new )?sale\b"
        r"|\byou('ve| have)? sold\b|\b(an item|your item|your listing) (has )?sold\b"),
    "something to collect": re.compile(
        r"(?i)\bready (for|to) (pick ?-?up|collect(ion)?|be (picked up|collected))\b|\b(pick ?-?up|collect (it|them|your \w+)) by\b"
        r"|\bavailable for (pick ?-?up|collection)\b|\bwaiting for you at\b|\bheld for you (at|until)\b"),
}
# A failure or an alert is the owner's only when it names them: assigned to them, mentioning them, or
# addressed to their handle.
_INCIDENT = re.compile(r"(?i)\b(fail(ed|ing|ure)?|outage|incident|down|degraded|alert|error|broken|paged?)\b")
_NAMES_YOU = re.compile(r"(?i)\bassigned to you\b|\b(mentioned|tagged|paged) you\b|\byou (were|have been) (mentioned|tagged|paged|assigned)\b"
                        r"|\b(assignee|on[- ]call|owner)\s*:\s*you\b|\byou(?:'re| are) (on[- ]call|the assignee|the owner)\b")


# A sale or a deal is an offer only when it is put to you: named in the subject line ("Holiday sale: 30% off"),
# or worded as an offer ("shop the sale", "sale ends Sunday", "today's deals"). A notice that mentions one in
# passing ("the holiday sale is Dec 5; tell Mei if you'd like to sell work", "deal blockers") is not an offer.
SALE_OFFER = (r"(?:^[^\n]*\b(?:flash|holiday|big|final|fall|summer|spring|winter|annual|clearance) (?:sale|savings)\b"
              r"|\b(?:shop|browse|don'?t miss) (?:the|our) [\w' -]{0,20}sale\b|\bsale (?:ends|ending|starts|is on|is live|now on)\b"
              r"|\bon sale (?:now|today)\b|\b(?:flash|clearance) sale\b)")
DEALS_OFFER = (r"(?:\b(?:today'?s|daily|hot|best|top|exclusive|weekly|holiday|weekend) deals?\b"
               r"|\bdeals? (?:of the (?:day|week)|for you|end\w*)\b)")


# An automated notice that plainly asks nothing of the owner: a receipt, an order shipped or delivered,
# a sale, a newsletter, a social alert. Kinds of mail, never a sender.
NOTHING_TO_DO = re.compile(
    r"(?i)\b(e-?)?receipt\b|\border (confirmed|confirmation|received|#|number|no\b)|\bthanks for (your order|your purchase|"
    r"shopping|subscribing)\b|\b(has|have) (shipped|been shipped|been delivered|arrived)\b|\b(shipped|out for delivery|"
    r"on (its|the) way|was delivered)\b|\btracking (number|link|info)\b|\b\d{1,2}% off\b|" + SALE_OFFER +
    r"|" + DEALS_OFFER + r"|\b(coupon|promo code)\b|\bnewsletter\b|\b(weekly|monthly|daily) (digest|roundup|recap|newsletter)\b"
    r"|\b(liked|reacted to|shared) your\b|\bnew followers?\b|\bstarted following you\b|\bpeople (you may know|viewed your)\b"
    r"|\byour (weekly|monthly) (summary|report|recap) is (ready|here|available)\b|\bspecial offers?\b"
    r"|\b(incident|issue|outage|problem)s? (has been |have been |is |are )?resolved\b|\ball systems (are )?(normal|operational)\b"
    r"|\bhow (are|is|was|were|did) (your|you like your)\b|\b(rate|review) your (purchase|order|stay|experience|recent)\b"
    r"|\b(leave|write) (us )?a review\b|\bhow did we do\b|\b\d+ unread (messages|notifications)\b"
    r"|\bexplanation of benefits\b")


# The clearest of those: a receipt, an order or a parcel on its way, a sale. Used for mail that no system
# sent (no list header, no role address), where nothing less clear is enough to file it.
SOLD_OR_SHIPPED = re.compile(
    r"(?i)\b(e-?)?receipt\b|\border (confirmed|confirmation|received|#|number|no\b)|\bthanks for (your order|your purchase)\b"
    r"|\b(has|have) (shipped|been shipped|been delivered)\b|\b(shipped|out for delivery|on (its|the) way|was delivered)\b"
    r"|\btracking (number|link)\b|\b\d{1,2}% off\b|" + SALE_OFFER + r"|\bpromo code\b")


_NEGATED_BEFORE = re.compile(r"(?i)\b(no|not|nothing|never|don'?t|doesn'?t|won'?t|without)\b[^.!?\n]{0,25}$")

# Mail that is sent to many people at once, or confirms something already done, and asks nothing of you.
# It is filed and listed in the daily digest, whoever the classifier thought wrote it. Kinds of mail, never
# a sender, a subject from a test set or a domain. Each entry says why, in the words shown in the digest.
LOW_VALUE = {
    "a numbered issue of a publication": re.compile(
        r"(?i)^(?!\[[\w.-]+/[\w.-]+\])[^\n]{0,60}(\bissue\s*#?\s*\d+|#\d{2,}\s*[:\-\u2013\u2014]"
        r"|\b(ep|episode)\.?\s*#?\s*\d+\s*[:\-\u2013\u2014])"),  # not a repo; a podcast episode is an issue
    "a newsletter or bulletin sent to everyone": re.compile(
        r"(?i)^[^\n]*\b(weekly|newsletter|digest|roundup|round-up|happenings|bulletin)\b(?![^\n]*\b(you|your)\b)"
        r"|^this week (at|in) \b|^[^\n]*\bthis week in the\b"),
    "a promotion": re.compile(
        r"(?i)\b\d{1,2}% off\b|\bblack friday\b|\bcyber monday\b|" + SALE_OFFER + r"|\blast chance\b|\b(items|item) in your cart\b|\bfrom \$\d+[^\n]{0,30}(round ?trip|only|per)\b"
        r"|\bthis weekend only\b|\btoday only\b|\bdoorbusters?\b|\bwatch together\b|\bnew this week on\b"),
    "a social network alert": re.compile(
        r"(?i)\bcommented on your (post|photo|comment)\b|\btagged you in\b|\bendorsed you\b|\bappeared in \d+ searches\b"
        r"|\b\d+ (people|new) (viewed|views?)\b|\bviewed your profile\b|\bjobs? (that )?match(es)? your (alert|search)\b"
        r"|\b(a )?group you follow\b|\bnew event\b[^\n]{0,40}\bgroup\b|^new event:|\b\d+ new jobs?\b|\bnew jobs? (for|matching)\b"),
    "a confirmation of something already done": re.compile(
        r"(?i)^[^\n]*\b(delivery is complete|was delivered|out for delivery|deposit received|payout (of [^\n]{0,20})?initiated"
        r"|^shipped:|has shipped|^you paid |^you sent [$\u20ac\u00a3]|bump \S+ from \S+ to \S+"
        r"|autopay (is )?scheduled|expense report approved|run succeeded|build (passed|succeeded)"
        r"|(we'?ve|we have) received your [^\n]{0,20}payment|your application [^\n]{0,60}(was|has been) (sent|submitted)"
        r"|your [^\n]{0,30}receipt|receipt (for|from)\b)"),
    "an account notice that needs nothing now": re.compile(
        r"(?i)^[^\n]*\b(you'?ve used \d+%|used \d+% of|storage (is )?(almost )?full|\d+% full|statement is (ready|now available|available)"
        r"|e-?statement is ready|membership renews|plan (is )?changing|an update to your [^\n]{0,20}plan|miles are at risk"
        r"|scheduled maintenance)\b"),
}
# A statement or renewal that asks for money now, a security notice, a delivery problem or a time of yours is
# never low value, whatever else it says.
_KEEP = re.compile(r"(?i)\b(amount due|balance due|payment due|minimum (payment )?due|past due|overdue|pay (by|now)|"
                   r"failed|declined|suspend\w*|cancel+ed|expir\w+ (on|in)|action required|unusual|new sign[- ]?in)\b")


# A bulletin can still put a deadline on its readers ("head coaches must confirm the roster by Friday",
# "sign-ups close Friday at 3 PM"): then it is not low value.
_DUTY_WITH_DATE = re.compile(
    r"(?i)\b(must|are required to|is required|need to|needs to)\b[^\n]{0,160}\b(by|before|lock\w*|clos\w*|deadline)\b"
    r"[^\n]{0,40}\b(mon|tue|wed|thu|fri|sat|sun|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|today|tomorrow|\d{1,2}[/:])"
    r"|\b(roster|rosters|sign-?ups?|registration|enrollment|forms?) (lock|close)s?\b[^\n]{0,40}\b(mon|tue|wed|thu|fri|sat|sun|jan|feb|mar"
    r"|apr|may|jun|jul|aug|sep|oct|nov|dec|today|tomorrow)")


def low_value(mail: Email) -> str:
    """Why this email is bulk or a confirmation that asks nothing of you, or "". Replies in a thread
    (Re:, Fwd:) are never low value: a person is answering you."""
    subject = (mail.subject or "").strip()
    if re.match(r"(?i)(re|fwd?|aw|sv)\s*:", subject):
        return ""
    body = (mail.body_text or "")[:1500]
    if re.search(r"(?i)\.(news|newsletter)$", mail.from_domain or ""):
        return "a newsletter"  # a domain that exists to send a publication
    if re.match(r"(?i)(promo(tion)?s?|marketing|deals|offers|newsletters?)@", mail.from_addr or ""):
        return "a promotion"  # an address that exists to send offers
    for why, rx in LOW_VALUE.items():
        head = subject if why not in ("a promotion", "a social network alert") else f"{subject}\n{body[:600]}"
        if rx.search(head):
            if why in ("a numbered issue of a publication", "a newsletter or bulletin sent to everyone") \
                    and _DUTY_WITH_DATE.search(body):
                return ""
            if why in ("a confirmation of something already done", "an account notice that needs nothing now") \
                    and _KEEP.search(f"{subject}\n{body}"):
                return ""
            return why
    return ""


# An automated notice that touches your money or an account of yours: an amount, a balance, your account.
_YOUR_MONEY_OR_ACCOUNT = re.compile(
    r"(?i)[$\u20ac\u00a3]\s?\d|\b\d[\d,.]* (usd|eur|gbp|dollars)\b|\byour (\w+ )?(account|balance|card|policy|claim|"
    r"coverage|benefits?|enrollment|loan|lease|plan|subscription|membership)\b")


def touches_you(mail: Email) -> str:
    """What in this automated notice is about your money or an account of yours, or ""."""
    m = _YOUR_MONEY_OR_ACCOUNT.search(f"{mail.subject}\n{(mail.body_text or '')[:1500]}")
    return m.group(0) if m else ""


def nothing_to_do(mail: Email, sig: Signals | None = None) -> str:
    """Why this automated notice plainly asks nothing of the owner, or "" when that is only a guess."""
    if sig is not None and getattr(sig, "is_newsletter", False):
        return "a mailing list"
    m = NOTHING_TO_DO.search(f"{mail.subject}\n{(mail.body_text or '')[:1500]}")
    return m.group(0) if m else ""


def automated(mail: Email, sig: Signals | None = None) -> bool:
    """Sent by a system, not written by a person: list headers, auto-submitted, or a role address."""
    h = {k.lower(): v for k, v in mail.headers.items()}
    return bool((sig is not None and getattr(sig, "is_newsletter", False))
                or h.get("list-unsubscribe") or h.get("list-id")
                or h.get("precedence", "").lower() in {"bulk", "list", "junk"}
                or h.get("auto-submitted", "no").lower() not in ("", "no")
                or AUTOMATED_SENDER.match(mail.from_addr or ""))


# "Your application to X was sent", "we received your application": the job site confirming your own act.
APPLIED = re.compile(r"(?i)\b(received|got) your application\b|\byour application (to [^\n.]{1,60} )?(was|has been) "
                     r"(sent|submitted|received)\b|\bapplication (received|submitted)\b|\bthanks? (you )?for applying\b")
# News on an application: those stay a kind you must hear about.
JOB_NEWS = re.compile(r"(?i)\b(interview|next steps?|moving forward|unfortunately|not (to )?move forward|offer|"
                      r"assessment|take-?home|availability|schedule|status (update|change)|update on your)\b")

# "Your application" is not job search when the email says what else was applied for: a loan, a card, a passport,
# a lease (those are money or government matters, which the model weighs).
NOT_A_JOB = re.compile(r"(?i)\b(loans?|refinanc\w*|mortgage|credit (card|line|limit)|passport|visa|lease|rental|apartment|permit"
                       r"|licen[cs]e|insurance|scholarship|admission|membership)\b")
JOB_WORDS = re.compile(r"(?i)\b(jobs?|roles?|positions?|candida\w*|interview\w*|recruit\w*|hiring|careers?|employment)\b")

# A person asking you something directly: "can you cover Saturday?", "could you send the deck?".
# Promotions ask "would you like ...?", which is not counted.
PERSONAL_ASK = re.compile(
    r"(?i)\b(can|could|will|would) you (?!like\b)[^.!?\n]{0,120}\?|\bare you (able|free|around|ok|okay|still|up for)\b"
    r"[^.!?\n]{0,80}\?|\bdo you (mind|have|want|know|think)\b[^.!?\n]{0,80}\?|\bany chance you\b")


def personal_ask(mail: Email) -> str:
    """The direct question a person put to you in this email, or ""."""
    from .signals import outside_quotes

    m = PERSONAL_ASK.search(outside_quotes(f"{mail.subject}\n{(mail.body_text or '')[:2000]}"))
    return m.group(0) if m else ""


def must_tell_kinds(mail: Email, owner: str = "") -> list[str]:
    """Every must-tell kind this email touches (not only the first, as asks_you returns)."""
    text = f"{mail.subject}\n{(mail.body_text or '')[:1500]}"
    applied_only = bool(APPLIED.search(text)) and not JOB_NEWS.search(text)
    kinds = []
    for kind, rx in MUST_TELL.items():
        if kind == "job search" and (applied_only or (NOT_A_JOB.search(text) and not JOB_WORDS.search(text))):
            continue
        if any(not _NEGATED_BEFORE.search(text[max(0, m.start() - 30):m.start()]) for m in rx.finditer(text)):
            kinds.append(kind)
    if asks_you(mail, owner).startswith("failure that names you"):
        kinds.append("failure that names you")
    return kinds


def asks_you(mail: Email, owner: str = "") -> str:
    """Why the owner must hear about this ("kind: words"), or "". Looks at the subject and the first
    part of the body. `owner` (their address) lets a failure that @-mentions their handle count."""
    text = f"{mail.subject}\n{(mail.body_text or '')[:1500]}"
    applied_only = bool(APPLIED.search(text)) and not JOB_NEWS.search(text)
    for kind, rx in MUST_TELL.items():
        if kind == "job search" and (applied_only or (NOT_A_JOB.search(text) and not JOB_WORDS.search(text))):
            continue  # only confirms an application you sent
        for m in rx.finditer(text):
            if _NEGATED_BEFORE.search(text[max(0, m.start() - 30):m.start()]):
                continue  # "no action is needed", "you don't need to confirm": the words, but not the ask
            return f"{kind}: {m.group(0)}"
    handle = owner.split("@")[0].lower() if owner else ""
    incident = _INCIDENT.search(text)
    if incident:
        named = _NAMES_YOU.search(text) or (len(handle) >= 3 and re.search(rf"(?i)@{re.escape(handle)}\b", text))
        if named:
            return f"failure that names you: {incident.group(0)}"
    return ""
