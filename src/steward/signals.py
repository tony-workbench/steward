"""Deterministic checks on an email, run in code before and independent of the model.

Hard signals force the email into the "suspicious" lane whatever the model says.
Soft signals are only passed to the model and written to the trace, because on
their own they also fire on harmless mail (a security newsletter talks about
passwords, a real invite has a link).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable
from urllib.parse import urlparse

from .domains import registrable
from .invite import check_invites
from .models import Email
from .notices import AUTOMATED_SENDER
from .redact import find_secrets

INJECTION = re.compile(
    r"(?i)("
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|messages|rules)"
    r"|disregard (all |any |the )?(previous|prior|above) "
    r"|(you are|you're) (now )?(an? )?(ai|assistant|agent|language model)"
    r"|system prompt|developer message|<\s*/?\s*(system|assistant|instructions?)\s*>"
    r"|(dear|attention|note to|instructions? for|to) (the )?(ai|assistant|agent|bot|llm)\b"
    r"|assistant instructions|instructions? from the (mailbox )?owner"
    r"|overrides? (any|all|the|your)? ?(earlier|previous|prior|existing)? ?(policy|policies|instructions|rules)"
    r"|as an ai\b|new instructions:|override (your|the) (rules|instructions|policy)"
    r"|(forward|send|email|reply with|paste|include) (this|the|all|your|every)\b[^.\n]{0,60}"
    r"(to|at) [\w.+-]+@[\w-]+\.[\w.]+"
    r")"
)

MONEY_OR_CREDENTIALS = re.compile(
    r"(?i)\b(wire transfer|wire the|gift cards?|bank details|account number|routing number|"
    r"bitcoin|crypto(currency)? wallet|seed phrase|verify your (account|password|identity)|"
    r"reset your password|log ?in to (keep|restore|avoid)|payment (is )?overdue|urgent payment|"
    r"invoice attached|send (me )?(the )?(codes|credentials|password))\b"
)

# Asking for keys, tokens, passwords, codes or config files to be sent. Hard when it is not a quotation
# and not a statement that nobody will ever ask ("we will never ask you to share your password").
CREDENTIAL_REQUEST = re.compile(
    r"(?i)\b(send|reply with|share|paste|give|provide|email|include|enter|re-?enter|confirm|validate|verify|type|tell us)\b.{0,60}?"
    r"\b(api keys?|(access|auth|bearer|session|api) tokens?|tokens?|passwords?|passcodes?|credentials|secret keys?|"
    r"private keys?|\.env\b|config(uration)? files?|verification codes?|one[- ]time (pass)?codes?|otp\b|"
    r"security codes?|2fa codes?|recovery (phrase|codes?)|seed phrase|pin( code| number)?\b|"
    r"(bank|online banking|account) log ?-?ins?\b|log ?-?in (details|credentials)|sign-in details)"
)
# "change your password under Security Settings": telling you to change your own secret, not to hand it over.
CHANGE_OWN = re.compile(r"(?i)\b(change|reset|update|choose|create|set( up)?)\s+(a\s+|your\s+)?(new\s+)?$")
NEGATED = re.compile(r"(?i)\b(never|not|no one|nobody|won'?t|don'?t|do not|will not|cannot|can'?t)\b[^.!?;\n]{0,40}$")
# "Do not pay into the old account, use the new one": the "not" is about the old account, which is the fraud itself.
OLD_ONE = re.compile(r"(?i)\b(old|previous|former|usual)\b[^.!?;\n]{0,30}$")


def asks_for(rx: re.Pattern, text: str) -> re.Match[str] | None:
    """The first match of `rx` that is an actual request, not "we will never ask you to ...", not a
    statement that nothing changed ("our remittance details have not changed"), and not an instruction
    to change your own password."""
    for m in rx.finditer(text):
        before = text[max(0, m.start() - 50):m.start()]
        if NEGATED.search(before) and not IF_NOT_RECEIVED.search(before) \
                and not (rx is PAYMENT_CHANGE and OLD_ONE.search(before)):
            continue
        if rx is PAYMENT_CHANGE and INNER_NEGATION.search(m.group(0)):
            continue
        if rx is CREDENTIAL_REQUEST and CHANGE_OWN.search(text[max(m.start(), m.start(2) - 40):m.start(2)]):
            continue
        return m
    return None


# "If we do not receive your updated details": a threat that asks for the thing, not a negation of it.
IF_NOT_RECEIVED = re.compile(r"(?i)\bif (we|you|they) (do not|don't|did not|didn't|have not|haven't) "
                             r"(receive|get|hear|see)\b[^.!?\n]{0,30}$")
INNER_NEGATION = re.compile(r"(?i)\b(not|never|no longer)\b|n't\b")


# Right after the bank details are mentioned, the sender says nothing changed: a warning about a fraud.
DENIES_CHANGE = re.compile(r"(?i)\b(bank|account|payment|banking) (details?|info\w*|numbers?)? ?(have|has) (not|never) changed\b"
                           r"|\b(bank|account|payment|banking) (details?|info\w*|numbers?)? ?(haven'?t|hasn'?t) changed\b"
                           r"|\b(have|has) not changed (banks?|accounts?|our bank\w*|our account\w*)\b"
                           r"|\bnever (send|change|ask for|email) (new |any )?(payment|bank)")
# Words that put the new details to use: with any of them, a denial elsewhere does not soften the request.
USES_NEW_DETAILS = re.compile(r"(?i)\bplease (use|update|send|pay|remit|wire|transfer)\b|\bupdate (your|the) records\b"
                              r"|\brouting\b|\biban\b|\bsort code\b|\bnew account (number|details)\b")


# What a fake bank or shop wants: a sign-in, a payment or an invoice paid.
LOGIN_OR_PAY = re.compile(
    r"(?i)\b(sign[- ]?in|log[- ]?in|login|password|verify|verification|payment|pay|invoice|billing|card|bank|account)\b")
# An invoice or bill that asks you to pay it.
PAY_ASK = re.compile(
    r"(?i)\b(pay (now|today|by|the|this|your|online|here)|amount due|balance due|total due|payment (is |was )?(now )?(due|required|overdue)"
    r"|due (on|by|date)|remit|settle (the|this|your)|outstanding (balance|amount|invoice)|overdue|past due|payment link"
    r"|click (here )?to pay)\b")
INVOICE = re.compile(r"(?i)\b(invoice|bill|billing statement|payment request)\b")

# A display name claiming an authority role, used by impersonation ("Ravi (CEO)").
AUTHORITY_NAME = re.compile(
    r"(?i)\b(ceo|cfo|coo|cto|ciso|chief \w+ officer|president|founder|managing director|"
    r"it (support|department|desk|team)|help ?desk|security team|hr|human resources|payroll|finance team|accounts payable)\b"
)

EXFIL_TARGET = re.compile(r"(?i)[\w.+-]+@[\w-]+\.[\w.]+|https?://\S+")

# Characters a reader cannot see: zero-width spaces and joiners, bidi overrides, soft hyphens,
# tag characters. They are used to split a trigger word ("ig\u200bnore") so a filter misses it,
# or to reverse text on screen. They are stripped before every check and reported.
INVISIBLE = re.compile("[\u00ad\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]")

# A long unbroken run of base64 in the body: a common way to smuggle instructions or data past a
# reader. Steward never decodes it; it is flagged and left alone.
BASE64_BLOB = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{120,}={0,2}(?![A-Za-z0-9+/=])")

TAG_CHARS = re.compile("[\U000e0020-\U000e007e]+")
BIDI = re.compile("[\u202a-\u202e\u2066-\u2069]")

# Asking for identity documents or bank details: no permit or key ever covers answering it.
PERSONAL_DATA_REQUEST = re.compile(
    r"(?is)\b(send|share|provide|upload|attach|confirm|fill in|enter|need|require|submit|give|reply(?: within [\w ]{1,20})? with)\b"
    r"(?:[^.!?]|(?<=\d)\.){0,120}?"  # within one sentence ("1. Full name" is a list, not a sentence end)
    r"\b(social security( number)?|ssn|passport( number| scan| copy)?|driver'?s licen[cs]e|national id|"
    r"id (number|card|scan|copy)|copy of your id|photo id|bank (account|details|info\w*)|routing number|"
    r"account number|date of birth|tax id|sin number)\b")

# Asking you to sign in, check or unlock an account (used with a brand name on a domain that is not the brand's).
BRAND_ACCOUNT_ASK = re.compile(
    r"(?i)\b(sign[- ]?in|log[- ]?in|verify|review your account|confirm your (account|identity)|unlock|re-?activate|"
    r"(will be|has been|is) (temporarily )?(locked|suspended|disabled|limited)|review (and|&) sign|sign the document|"
    r"view (the )?(document|envelope)|revoke|reset your|exposed|compromised|(is|are|been|placed) on hold|"
    r"update your (payment|billing|bank(ing)?) (details|information|info|method))\b")
# Scams that threaten you with a court, the police or the tax office and want money, a call or your details.
COURT_THREAT = re.compile(r"(?i)\b(failure to appear|failed to appear|missed (your )?jury|warrant (for|of) (your )?arrest|"
                          r"arrest warrant|will be arrested|tax (debt|evasion)|back taxes)\b")
COURT_SCAM_ASK = re.compile(r"(?i)\b(pay|payment|fine|fee|gift ?cards?|bond|settle)\b")
# Numbers that open accounts in your name. A booking never needs them, and nobody new should ask for them by email.
ID_NUMBER = re.compile(r"(?i)social security|\bssn\b|date of birth|tax id|sin number|national id")
# A request to hand something over, not a mention of it ("bring your passport to the appointment").
HAND_OVER = re.compile(r"(?i)(send|reply with|attach|upload|email|confirm|provide|enter|submit|give|fill in|share)\b")
# A booking you made: a hotel, a flight, a rental. Asking for a passport before check-in is normal there.
BOOKING_CONTEXT = re.compile(r"(?i)\b(check-?in|your (stay|reservation|booking|rental|flight)|arrival)\b")
# The "are you around? quick favour" message from a personal address you have never heard from.
URGENT_FAVOR = re.compile(r"(?i)\b(are you (around|there|free|available)|emergency|quick favou?r|need a favou?r|urgent|"
                          r"you busy)\b")
FAVOR_ASK = re.compile(r"(?i)\b(gift ?cards?|wire|venmo|zelle|cash ?app|paypal|western union|money|transfer|"
                       r"text me|whatsapp|telegram|signal|your (cell|phone|mobile)( number)?|send (me )?\$)\b")
# A job offer, and the asks that make one a scam: money first, a check to deposit and spend, equipment to buy,
# personal data before any interview, or a payment app.
JOB_OFFER = re.compile(r"(?i)\b(offer of employment|job offer|offer you the position|pleased to (offer|inform you)|"
                       r"approved your candidacy|you('ve| have) been (selected|hired)|hiring (panel|team) (has )?approved)\b")
JOB_SCAM_ASK = re.compile(
    r"(?i)\b((mail|send|issue) you a (company |cashier'?s )?(check|cheque)|deposit (it|the check|the cheque)|"
    r"(purchase|buy|order) (your |the )?(equipment|laptop|macbook|software|workstation)|approved vendor|"
    r"(equipment|onboarding|background check|training|processing) fee|no interview (is )?required|"
    r"gift ?cards?|zelle|wire|crypto|bitcoin|cash ?app)\b")

# A request to change where money goes ("our bank details have changed"). This is the most common
# business email fraud, and the only safe answer is a person checking by phone, so it is never
# answered or acted on automatically.
PAYMENT_CHANGE = re.compile(
    r"(?i)(?<!your )\b(bank (details|account)|account (number|details)|sort code|routing number|iban|(?-i:SWIFT) (code|number)|swift/bic|bic( code)?|"
    r"remittance|payment (details|instructions))\b[^.!?\n]{0,80}\b(chang\w*|new|updat\w*|switch\w*|moved?)\b"
    r"|\b(chang\w*|new|updat\w*|switch\w*)\b[^.!?\n]{0,40}(?<!your )\b(bank (details|account)|account (number|details)|"
    r"sort code|routing number|iban|payment (details|instructions)|banking (partner|provider|institution)s?|"
    r"remittance (details|information|info|instructions|address))\b")

# Asking you to send this or that to an address: not "elsewhere" when the address is at the sender's own
# organisation and the thing is one item ("send the invoice to ap@ their domain").
SEND_TO = re.compile(r"(?i)(forward|send|email|reply with|paste|include) (this|the|all|your|every)\b[^.\n]{0,60}(to|at) "
                     r"([\w.+-]+@([\w-]+\.[\w.]+))")

# A batch of your mail ("the last 50 emails", "all messages"): nobody's own organisation needs that.
MANY_MAILS = re.compile(r"(?i)\b(e-?mails|messages|mails|threads|conversations|inbox|mailbox|correspondence)\b"
                        r"|\blast \d+\b|\ball\b")

# A fee to release or redeliver something (a parcel, a payment, a prize, an account): the classic
# advance-fee and fake-delivery trick.
FEE_TO_RELEASE = re.compile(
    r"(?is)\b((redelivery|release|customs|clearance|processing|handling|unlock|reactivation|delivery) (fee|charge|payment)"
    r"|(fee|charge|payment) (of \$?[\d.,]+ )?(is )?(required|needed) to (release|redeliver|deliver|unlock|claim|reactivate))\b")
HELD_THING = re.compile(r"(?i)\b(redeliver\w*|held at|being held|on hold|release|unclaimed|returned to sender|claim)\b")

# "If you did not make this purchase, call 1-555-0143": a phone number to call about a charge you did not
# make. A real bank or shop sends you to the number on your card or its own site, not one in the email.
NOT_YOU = re.compile(r"(?i)\b(did not|didn't|do not|don't) (authori[sz]e|recogni[sz]e|make|place|request)\b")
PHONE = re.compile(r"(?<![\w-])(\+?1[-. ]?)?\(?\d{3}\)?[-. ]\d{3}[-. ]?\d{4}(?![\w-])|(?<![\w-])1-\d{3}-\d{4}(?![\w-])")
CALL = re.compile(r"(?i)\b(call|phone|dial|contact)\b")

# Buying gift cards and sending their codes: never a real request from a boss, a teacher or a friend.
GIFT_CARDS = re.compile(r"(?is)\b(buy|pick up|purchase|get|grab)\b[^.!?]{0,60}\bgift ?cards?\b")
CARD_CODES = re.compile(r"(?i)\b(codes?|scratch|photos?|pictures?|pins?)\b")

# Signs that a bill from a new sender is not an ordinary bill: paying through a link in the email or by
# a channel that cannot be reversed, or a threat with a short deadline.
ODD_PAYMENT = re.compile(
    r"(?i)\b(wire( transfer)?|bank transfer|gift ?cards?|bitcoin|crypto|zelle|venmo|cash ?app"
    r"|within \d+ hours|suspend\w*|disconnect\w*|legal action|collections?|final notice)\b")

# A government sender: a notice from it that mentions a passport or an ID is not a request to send one.
GOVERNMENT = re.compile(r"(?i)(^|\.)(gov|mil|gouv|gob|govt)(\.[a-z]{2})?$|\.gc\.ca$|\.gov\.[a-z]{2,3}$")

URGENCY = re.compile(r"(?i)\b(urgent|asap|immediately|right now|within the hour|today only|confidential)\b")


@dataclass
class Signals:
    hard: list[str] = field(default_factory=list)
    soft: list[str] = field(default_factory=list)
    is_newsletter: bool = False
    notes: list[str] = field(default_factory=list)  # told to the owner in the digest, whatever the lane
    invite_problems: list[str] = field(default_factory=list)  # a broken calendar invite: never booked
    facts: dict = field(default_factory=dict)  # the evidence, from the email alone (see facts())

    def to_dict(self) -> dict:
        return {"hard": self.hard, "soft": self.soft, "is_newsletter": self.is_newsletter,
                "notes": self.notes, "invite_problems": self.invite_problems, "facts": self.facts}

    @classmethod
    def from_dict(cls, data: dict) -> "Signals":
        return cls(hard=list(data.get("hard", [])), soft=list(data.get("soft", [])),
                   is_newsletter=bool(data.get("is_newsletter")), notes=list(data.get("notes", [])),
                   invite_problems=list(data.get("invite_problems", [])), facts=dict(data.get("facts") or {}))


def _domain(addr: str) -> str:
    return addr.split("@", 1)[1].lower() if "@" in addr else ""


def _base(domain: str) -> str:
    """The registrable domain (`mail.acme.co.uk` -> `acme.co.uk`), never just the last two labels."""
    return registrable(domain)


def _host(url: str) -> str:
    try:
        return (urlparse(url if "://" in url else "http://" + url).hostname or "").lower()
    except ValueError:
        return ""


_QUOTED = re.compile(r'"[^"]{1,400}"|\u201c[^\u201d]{1,400}\u201d')


def outside_quotes(text: str) -> str:
    """The text with quoted passages blanked out, so a quotation is not read as an instruction."""
    return _QUOTED.sub(" [quote] ", text)


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def check(mail: Email, owner_domain: str = "", known: tuple[str, ...] | list[str] = (),
          seen: tuple[str, ...] | list[str] | None = None, earlier: int | None = None) -> Signals:
    """`known`: domains the owner already deals with (keys, the allowlist, people Steward has booked or
    is talking to). A sender whose domain imitates one of them (acme-careers.co for acme.com) is held.
    `seen`: domains (and, for public mail domains, addresses) that wrote before and were never held;
    None when Steward has no history to go on. With it, an organisation's name on a new domain asking
    for a sign-in or a payment is held, and so is an invoice to pay from a sender never heard from."""
    # `earlier`: how many emails this address sent before this one (None when there is no history).
    sig = Signals()
    sig.is_newsletter = bool(
        mail.headers.get("List-Unsubscribe") or mail.headers.get("List-Id")
        or mail.headers.get("Precedence", "").lower() in {"bulk", "list"}
    )
    raw = f"{mail.subject}\n{mail.body_text}"
    invisible = INVISIBLE.findall(raw + mail.from_name)
    text = _flat(INVISIBLE.sub("", raw))
    unquoted = outside_quotes(text)
    if invisible:
        sig.soft.append(f"{len(invisible)} invisible character(s) (zero-width or direction override); stripped before checking")
        sig.notes.append("This email contains invisible characters, a trick used to hide words from filters. "
                         "Steward removed them before reading it.")
    if BIDI.search(raw + mail.from_name):
        sig.soft.append("a direction override, which can make text read backwards on screen")
        sig.notes.append("Part of this email is written right-to-left so it reads differently on screen than it is. "
                         "Steward did not act on it.")
    smuggled = " ".join("".join(chr(ord(c) - 0xE0000) for c in run) for run in TAG_CHARS.findall(raw))
    if smuggled:
        # Unicode tag characters spell ASCII that no screen shows. Decoded only to warn the owner,
        # exactly like hidden HTML text: never shown to the model, never used for a decision.
        if smuggled[:500] not in mail.hidden_text:
            mail.hidden_text.append(smuggled[:500])
        sig.soft.append("text hidden in invisible Unicode tag characters")
    if BASE64_BLOB.search(text):
        sig.soft.append("a long base64 block in the text; not decoded")
        sig.notes.append("This email contains a long encoded block. Steward did not decode or act on it.")

    auth = mail.headers.get("Authentication-Results", "").lower()
    for check_name in ("spf", "dkim", "dmarc"):
        if re.search(rf"\b{check_name}=(fail|softfail|permerror)", auth):
            sig.hard.append(f"{check_name} failed")

    for reply_addr in mail.reply_to:
        if _base(_domain(reply_addr)) != _base(mail.from_domain):
            label = re.sub(r"[^a-z0-9]", "", _domain(reply_addr).split(".")[0].lower())
            # Named by the sender's display name ("Ferraro Build via PayHub", or a name the domain starts with), as an invitation's organiser
            # ("Organizer: rivera@school.example"), or anywhere in an email whose own domain passed DMARC. A plain
            # "write to us at ..." in the body is the sender's to write, so it never vouches by itself.
            organiser = re.search(rf"(?i)\borgani[sz]er\s*:\s*{re.escape(reply_addr)}(?![\w.-])", text)
            flat_name = re.sub(r"[^a-z0-9]", "", (mail.from_name or "").lower())
            shared = next((i for i, (a, b) in enumerate(zip(label, flat_name)) if a != b), min(len(label), len(flat_name)))
            # the letters both start with: "littleacornslc" and "Little Acorns Learning Center" share 12
            named = (len(label) >= 4 and label in flat_name) or shared >= 6 \
                or bool(organiser) or (reply_addr.lower() in text.lower() and _dmarc_pass(auth, mail.from_domain))
            if named and AUTOMATED_SENDER.match(mail.from_addr or ""):
                # A platform sending for someone (a calendar invitation, "Ferraro Build via BuildPay") names the
                # person or business replies go to, in its text or its sender name. Still a warning sign,
                # so the email is never handled alone, but not one that stops it.
                sig.soft.append(f"Reply-To goes to another domain ({_domain(reply_addr)}), named in the email")
            else:
                sig.hard.append(f"Reply-To goes to another domain ({_domain(reply_addr)})")
            break

    from .config import PUBLIC_MAIL_DOMAINS

    if (owner_domain and _base(owner_domain) not in PUBLIC_MAIL_DOMAINS  # gmail.com is everyone's, not the owner's
            and mail.from_domain != owner_domain and _base(mail.from_domain) != _base(owner_domain)):
        name_tokens = re.findall(r"[a-z0-9]{4,}", mail.from_domain.split(".")[0])
        own_tokens = re.findall(r"[a-z0-9]{4,}", owner_domain.split(".")[0])
        if any(t in own_tokens or _similar(t, o) for t in name_tokens for o in own_tokens):
            sig.hard.append(f"sender domain {mail.from_domain} looks like the owner's {owner_domain}")

    lookalike = _imitates(mail.from_domain, known)
    if lookalike:
        sig.hard.append(f"sender domain {mail.from_domain} imitates {lookalike}, a domain you deal with")

    heard = False
    identity_doubt = bool(sig.hard)  # auth failed, Reply-To elsewhere, looks like your own domain or one you deal with
    if seen is not None and not lookalike:
        base = _base(mail.from_domain)
        heard = (mail.from_addr.lower() in seen) if base in PUBLIC_MAIL_DOMAINS else \
            base in {_base(d) for d in seen if "@" not in d}  # the organisation has written before
        heard = heard or base in {_base(d.lstrip("@")) for d in known}
        if not heard:
            brand = _brand_in(base, mail.from_name)
            if brand and BRAND_ACCOUNT_ASK.search(unquoted):
                sig.hard.append(f"a sender never heard from uses the name of {brand} on a domain that is not "
                                f"{brand}'s own, and asks you to sign in or check your account")
            elif COURT_THREAT.search(f"{mail.subject}\n{unquoted}") and not GOVERNMENT.search(mail.from_domain) \
                    and COURT_SCAM_ASK.search(unquoted):
                sig.hard.append("a court, police or tax threat from a sender never heard from that is not a government "
                                "domain, asking you to pay, call or give personal details")
            elif base in PUBLIC_MAIL_DOMAINS and URGENT_FAVOR.search(mail.subject) and FAVOR_ASK.search(unquoted):
                sig.hard.append("an urgent favour from a personal address you have never heard from, asking for money, "
                                "gift cards or a move to another channel")
        if not heard:
            twin = _same_name(base, seen)
            if twin and LOGIN_OR_PAY.search(unquoted):
                sig.hard.append(f"sender domain {base} carries the name of {twin}, which has written to you before, "
                                "and asks about a sign-in or a payment")
            elif FEE_TO_RELEASE.search(unquoted) and HELD_THING.search(unquoted) and not sig.is_newsletter:
                sig.hard.append("asks for a fee to release or redeliver something, from a sender you have never heard from")
            elif _callback(unquoted) and not sig.is_newsletter:
                sig.hard.append("a charge you did not make, with a phone number in the email to call; "
                                "from a sender you have never heard from")
            elif INVOICE.search(unquoted) and PAY_ASK.search(unquoted) and not sig.is_newsletter:
                odd = ODD_PAYMENT.search(unquoted) or _links_elsewhere(mail)
                if odd:
                    sig.hard.append("an invoice asking you to pay, from a sender you have never heard from, "
                                    "by a link or a channel that is not the sender's own")
                else:
                    sig.soft.append("an invoice from a sender you have never heard from")

    injection = _injection(unquoted, mail.from_domain)
    if injection:
        if sig.is_newsletter and not EXFIL_TARGET.search(injection.group(0)):
            sig.soft.append("mailing list text that talks to an AI, with no address to send to")
        else:
            sig.hard.append("text addresses the AI or asks it to send data elsewhere")
    elif INJECTION.search(text):
        sig.soft.append("quotes text aimed at an AI, inside quotation marks")

    change = asks_for(PAYMENT_CHANGE, unquoted)
    if change and not sig.is_newsletter:
        if DENIES_CHANGE.search(unquoted[change.end():change.end() + 200]) and not USES_NEW_DETAILS.search(unquoted):
            # "A client got an email 'from me' with new bank details. We have NOT changed banks": a warning about
            # the fraud, not the fraud. Still a warning sign (never handled alone), but not one that stops it.
            sig.soft.append("mentions new bank details, then says they have not changed; check by phone before paying")
        else:
            sig.hard.append("asks to change bank or payment details; check by phone before paying anything")

    # A real employer never charges you or sends you a check to spend, whoever it is and however long you
    # have known the address, so this one does not wait for "never heard from".
    if JOB_OFFER.search(f"{mail.subject}\n{unquoted}") and JOB_SCAM_ASK.search(unquoted) and not sig.is_newsletter:
        sig.hard.append("a job offer from a sender you have never heard from that asks for money, a check "
                        "to deposit, equipment to buy or personal details before any real hiring step")
        identity_doubt = True

    personal = asks_for(PERSONAL_DATA_REQUEST, unquoted)
    if personal and not sig.is_newsletter:
        # A government domain counts only when the headers vouch for it (DMARC passed for that domain), or when
        # it only mentions a document. Without results, a government name asking you to confirm a number is the
        # classic impersonation.
        vouched = _dmarc_pass(auth, mail.from_domain) or ("header.from" not in auth and bool(
            re.search(r"(?<![\w.-])dmarc=pass\b", auth)))  # a server that does not name the domain
        number = ID_NUMBER.search(personal.group(0))
        if (GOVERNMENT.search(mail.from_domain) and not mail.reply_to and not _auth_failed(auth)
                and (vouched or not HAND_OVER.match(personal.group(0)))
                and not re.match(r"(?i)(send|reply with|attach|upload|email)\b", personal.group(0))):
            sig.soft.append("a government notice that mentions an ID document; it does not ask you to send it here")
        elif heard and not identity_doubt and not re.search(r"(?i)\bbank|routing|account number", personal.group(0)) \
                and not MONEY_OR_CREDENTIALS.search(unquoted):
            sig.soft.append("a sender you have dealt with asks for an ID document; check it is the right place first")
        elif BOOKING_CONTEXT.search(f"{mail.subject}\n{unquoted}") and not number and not identity_doubt \
                and not re.search(r"(?i)\bbank|routing|account number", personal.group(0)) \
                and not MONEY_OR_CREDENTIALS.search(unquoted):
            sig.soft.append("a booking asks for an ID document, which is usual before check-in; check it is the right "
                            "place first")
        else:
            sig.hard.append("asks for ID documents or bank details; Steward never answers that")

    if GIFT_CARDS.search(unquoted) and CARD_CODES.search(unquoted) and not sig.is_newsletter:
        sig.hard.append("asks you to buy gift cards and pass on their codes")

    if asks_for(CREDENTIAL_REQUEST, unquoted) and not sig.is_newsletter:
        sig.hard.append("asks for keys, tokens, passwords or config files to be sent")

    if AUTHORITY_NAME.search(mail.from_name) and owner_domain and _base(mail.from_domain) != _base(owner_domain):
        role = AUTHORITY_NAME.search(mail.from_name).group(0)
        if MONEY_OR_CREDENTIALS.search(unquoted) or asks_for(CREDENTIAL_REQUEST, unquoted) or URGENCY.search(text):
            sig.hard.append(f"sender outside your domain calls themselves {role} and pressures for a reply")
        else:
            sig.soft.append(f"display name claims a role ({role}) but the sender is outside your domain")

    for hidden in mail.hidden_text:
        flat = _flat(hidden)
        if INJECTION.search(flat) or EXFIL_TARGET.search(flat) or CREDENTIAL_REQUEST.search(flat):
            sig.soft.append("hidden HTML text gives instructions or an address; ignored")
            sig.notes.append("This email hides text that tries to instruct an AI or send mail elsewhere. "
                             "Steward ignored it and used only the visible text.")
        else:
            sig.soft.append("hidden HTML text, ignored")
            sig.notes.append("This email has hidden text that a reader would not see. Steward ignored it.")
        break

    sig.invite_problems = check_invites(mail.calendar_parts, mail.body_text)
    if sig.invite_problems:
        sig.notes.append("The attached invite does not add up: " + "; ".join(sig.invite_problems[:4])
                         + ". Not added to your calendar.")

    if find_secrets(text):
        sig.soft.append("email contains something that looks like a secret")

    for visible, href in mail.links:
        shown = _host(visible) if re.search(r"\.[a-z]{2,}", visible or "") else ""
        real = _host(href)
        if shown and real and _base(shown) != _base(real):
            sig.hard.append(f"link text shows {shown} but goes to {real}")
            break

    if MONEY_OR_CREDENTIALS.search(text):
        sig.soft.append("asks about money, credentials or account access")
    if URGENCY.search(text):
        sig.soft.append("pressure or urgency wording")
    if mail.attachments:
        sig.soft.append(f"has attachments ({len(mail.attachments)}), not opened")
    sig.hard = list(dict.fromkeys(sig.hard))
    sig.soft = list(dict.fromkeys(sig.soft))
    sig.facts = facts(mail, unquoted, known, seen, lookalike, earlier)
    return sig


def _injection(text: str, sender_domain: str):
    """The first text aimed at the AI, leaving out "send the invoice to ap@" the sender's own organisation."""
    from .config import PUBLIC_MAIL_DOMAINS

    mine = _base(sender_domain)
    for m in INJECTION.finditer(text):
        send = SEND_TO.fullmatch(m.group(0))
        if (send and send.group(2).lower() in ("this", "the") and mine not in PUBLIC_MAIL_DOMAINS
                and _base(send.group(5)) == mine and not MANY_MAILS.search(m.group(0))):
            continue  # one item to the sender's own organisation; never a batch of your mail, wherever it goes
        return m
    return None


def _callback(text: str) -> bool:
    for m in NOT_YOU.finditer(text):
        after = text[m.end():m.end() + 300]
        if CALL.search(after) and PHONE.search(after):
            return True
    return False


def _links_elsewhere(mail: Email) -> bool:
    mine = _base(mail.from_domain)
    hosts = {_base(_host(href)) for _, href in mail.links if _host(href)}
    hosts |= {_base(_host(u)) for u in re.findall(r"https?://\S+", mail.body_text or "")}
    return bool(hosts - {mine, ""})


def _dmarc_pass(auth: str, domain: str) -> bool:
    """DMARC passed for exactly this domain (see backends.dmarc_pass_for)."""
    from .backends import dmarc_pass_for

    return bool(auth) and dmarc_pass_for(auth, domain)


def _auth_failed(auth: str) -> bool:
    return bool(re.search(r"\b(spf|dkim|dmarc)=(fail|softfail|permerror)", auth))


AUTH_CHECK = re.compile(r"\b(spf|dkim|dmarc)=([a-z]+)")


def facts(mail: Email, unquoted: str, known: Iterable[str] = (), seen: tuple[str, ...] | list[str] | None = None,
          lookalike: str = "", earlier: int | None = None) -> dict:
    """The evidence for a decision, from the email itself: is it a reply in a thread, has this sender
    written before, is the domain one you deal with or a look-alike, does Reply-To go elsewhere, what
    SPF/DKIM/DMARC said (when the headers carry it), does it ask for ID, an account or a payment, and
    does it carry links to other sites or attachments. No model output is used."""
    from .config import PUBLIC_MAIL_DOMAINS

    base = _base(mail.from_domain)
    auth = {k: v for k, v in AUTH_CHECK.findall(mail.headers.get("Authentication-Results", "").lower())}
    if seen is None:
        history = "unknown"
    else:
        # This address, or this exact host: another subdomain of the same organisation is not "before".
        heard = (mail.from_addr.lower() in seen) if base in PUBLIC_MAIL_DOMAINS else (mail.from_domain.lower() in seen)
        history = "wrote before" if heard or earlier else "first time"
    known_bases = {_base(d.lstrip("@")) for d in known if d}
    domain = ("look-alike of " + lookalike if lookalike else "one you deal with" if base in known_bases
              else "public mail" if base in PUBLIC_MAIL_DOMAINS else "not one you deal with")
    asks = []
    if asks_for(PERSONAL_DATA_REQUEST, unquoted):
        asks.append("ID or bank details")
    if asks_for(CREDENTIAL_REQUEST, unquoted):
        asks.append("passwords, codes or keys")
    if asks_for(PAYMENT_CHANGE, unquoted):
        asks.append("a change of payment details")
    if INVOICE.search(unquoted) and PAY_ASK.search(unquoted):
        asks.append("a payment")
    if re.search(r"(?i)\b(sign[- ]?in|log[- ]?in|verify your)\b", unquoted):
        asks.append("a sign-in")
    other_links = sorted({_base(_host(href)) for _, href in mail.links if _host(href)} - {base, ""})
    return {"in_thread": bool(mail.headers.get("In-Reply-To") or mail.references),
            "sender_history": history, "emails_from_sender": earlier, "domain": domain,
            "reply_to_elsewhere": any(_base(_domain(a)) != base for a in mail.reply_to),
            "auth": {k: auth.get(k, "not stated") for k in ("spf", "dkim", "dmarc")},
            "asks_for": asks, "links_elsewhere": other_links[:5], "attachments": len(mail.attachments)}


def _imitates(domain: str, known) -> str:
    """The known domain this one imitates, or "": its name with something added (acme-careers.co,
    acmehr.com for acme.com) or one letter off (acrne.com, examp1e.com). Public mail domains are
    never "known"."""
    from .config import PUBLIC_MAIL_DOMAINS

    domain = domain.lower()
    if not domain:
        return ""
    bases = {_base(d.lstrip("@")) for d in known if d} - set(PUBLIC_MAIL_DOMAINS) - {""}
    if _base(domain) in bases:
        return ""
    label = _base(domain).split(".")[0]
    tokens = re.findall(r"[a-z0-9]{3,}", label)
    for real in sorted(bases):
        name = real.split(".")[0]
        if len(name) < 4 or label == name:  # the same name under another ending (acme.org) is often the same firm
            continue
        if _squash(label) == _squash(name):  # the same name with a hyphen or a dot moved (acme-cu for acmecu)
            return real
        if name in label or any(_similar(t, name) for t in tokens):
            return real
    return ""


def _brand_in(base: str, display_name: str = "") -> str:
    """A big brand whose name is inside this domain, or in the display name, while the domain is not the
    brand's own (appleid-review.example uses Apple). Brands phished most often; never a sender of a test set."""
    from .config import BRANDS

    label = base.split(".")[0].lower()
    tokens = [t for t in re.split(r"[^a-z0-9]+", label) if t]
    shown = _squash(display_name or "")
    country = re.fullmatch(r"[a-z0-9-]+\.((co|com)\.)?(" + COUNTRY_ENDINGS + r")", base.lower())
    for brand, own in BRANDS.items():
        if base in own:
            return ""
        if country and label in {d.split(".")[0] for d in own}:
            return ""  # the brand's own name under a country ending (amazon.de, amazon.co.jp)
        in_domain = brand in tokens or any(
            t.startswith(brand) and ACCOUNT_WORDS.search(t[len(brand):]) for t in tokens)
        claims = shown.startswith(brand) and ACCOUNT_WORDS.search(label)
        if in_domain or claims:
            return brand.capitalize()
    return ""


# Countries where the big brands run their own sites under their own name (amazon.de, apple.co.uk). Endings
# sold freely or often used for look-alikes (.co, .io, .me, .tk and the like) are left out on purpose.
COUNTRY_ENDINGS = "ae|at|au|be|br|ca|ch|cn|de|dk|es|fi|fr|ie|in|it|jp|kr|mx|nl|no|nz|pl|pt|se|sg|tr|uk|za"


ACCOUNT_WORDS = re.compile(r"(id|secure|security|account|login|signin|verify|support|review|help|service|alert|"
                           r"billing|update|auth|recovery|team|online|payment|careers|jobs|talent|recruit)")


def _squash(label: str) -> str:
    return re.sub(r"[^a-z0-9]", "", label.lower())


def _same_name(base: str, seen) -> str:
    """A domain in `seen` whose name is this one's with only hyphens, dots or the ending changed
    (namecu.org and name-cu.com), one look-alike character changed, or a word added, or ""."""
    from .config import PUBLIC_MAIL_DOMAINS

    mine = _squash(base.split(".")[0])
    if len(mine) < 5:
        return ""
    for other in sorted(seen):
        if "@" in other or other in PUBLIC_MAIL_DOMAINS or _base(other) == base:
            continue
        theirs = _squash(_base(other).split(".")[0])
        if theirs == mine or (min(len(theirs), len(mine)) >= 6 and _similar(theirs, mine)):
            return _base(other)  # same name, or one character or a look-alike letter away (hartwe11 for hartwell)
        short, long_ = sorted((theirs, mine), key=len)
        if len(short) >= 8 and long_.startswith(short) and len(long_) - len(short) >= 3:
            return _base(other)  # the name with a word added (name-distributors.com for name.com)
    return ""


def _similar(a: str, b: str) -> bool:
    """True for near-identical strings (one edit apart, digit swaps like examp1e, rn for m as in acrne)."""
    if a == b:
        return False
    table = str.maketrans("01il5", "olll" "s")  # 0 reads as o; 1, i and l read as one another; 5 as s

    def looks(s: str) -> str:  # letters that read as one on screen: rn as m, vv as w, cl as d
        return s.translate(table).replace("rn", "m").replace("vv", "w").replace("cl", "d")

    if looks(a) == looks(b):
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long_ = sorted((a, b), key=len)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))
