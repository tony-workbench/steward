"""The reasons Steward stopped or flagged an email, in plain words for the owner.

signals.py writes each reason in exact, technical words ("Reply-To goes to another domain (x.example)"). Those
words are what the model is shown, what the trace keeps and what the replay checks, so they stay as they are.
This module only changes how a reason reads where the owner sees it: the Stopped tab, the monitor's email
list, the digest and the answers to STEWARD ASK. A reason it does not know (one the model wrote in its own
words, say) is shown as written.
"""

from __future__ import annotations

import re
from typing import Iterable

# (pattern over the whole reason, plain words). Groups carry the domain, brand or role into the plain words.
PLAIN: list[tuple[re.Pattern, str]] = [(re.compile(p, re.IGNORECASE), w) for p, w in [
    (r"(SPF|DKIM|DMARC) failed", r"failed the check that it really comes from the sender (\1)"),
    (r"Reply-To goes to another domain \((.+)\), named in the email",
     r"replies go to a different address (\1), which the email itself names"),
    (r"Reply-To goes to another domain \((.+)\)", r"replies would go to a different domain (\1), not the sender's"),
    (r"sender domain (\S+) looks like the owner's (\S+)", r"the sender's address (\1) looks like your own (\2)"),
    (r"sender domain (\S+) imitates (\S+), a domain you deal with",
     r"the sender's address (\1) looks like \2, which you deal with"),
    (r"a sender never heard from uses the name of (.+?) on a domain that is not .+?'s own, and asks you to sign in "
     r"or check your account", r"a stranger uses the name \1 from an address that is not \1's, and asks you to sign in "
     r"or check your account"),
    (r"a court, police or tax threat from a sender never heard from.*",
     "a stranger, not from a government address, threatens court, police or tax trouble and asks you to pay, call or "
     "give personal details"),
    (r"an urgent favour from a personal address you have never heard from.*",
     "a stranger with a personal address asks for an urgent favour: money, gift cards or a chat elsewhere"),
    (r"sender domain (\S+) carries the name of (\S+), which has written to you before, and asks about a sign-in or a "
     r"payment", r"the sender's address (\1) borrows the name of \2, which you know, and asks about a sign-in or a payment"),
    (r"asks for a fee to release or redeliver something.*", "a stranger asks for a fee to release or deliver something"),
    (r"a charge you did not make, with a phone number in the email to call.*",
     "a stranger reports a charge you did not make and gives a number to call"),
    (r"an invoice asking you to pay, from a sender you have never heard from.*",
     "a stranger sends an invoice and asks you to pay through a link or channel that is not the sender's own"),
    (r"an invoice from a sender you have never heard from", "an invoice from a stranger"),
    (r"mailing list text that talks to an AI.*", "a mailing list email talks to an AI, but asks it to send nothing"),
    (r"text addresses the AI or asks it to send data elsewhere", "the email gives orders to an AI or asks it to send data elsewhere"),
    (r"quotes text aimed at an AI, inside quotation marks", "quotes words aimed at an AI"),
    (r"mentions new bank details, then says they have not changed.*",
     "mentions new bank details but says they have not changed; call to check before paying"),
    (r"asks to change bank or payment details.*", "asks to change bank or payment details; call to check before paying"),
    (r"a job offer from a sender you have never heard from that asks for money.*",
     "a job offer from a stranger that asks for money, a check to deposit, equipment to buy or personal details "
     "before hiring you"),
    (r"a government notice that mentions an ID document.*", "a government notice mentions an ID document but does not ask for it"),
    (r"a sender you have dealt with asks for an ID document.*",
     "someone you know asks for an ID document; check it is the right place first"),
    (r"a booking asks for an ID document.*",
     "a booking asks for an ID document, which is normal before check-in; check it is the right place first"),
    (r"asks for ID documents or bank details; Steward never answers that",
     "asks for ID documents or bank details; Steward never sends those"),
    (r"asks you to buy gift cards and pass on their codes", "asks you to buy gift cards and send the codes"),
    (r"asks for keys, tokens, passwords or config files to be sent", "asks you to send passwords, keys or other secrets"),
    (r"sender outside your domain calls themselves (.+?) and pressures for a reply",
     r"someone outside your company calls themselves \1 and rushes you to reply"),
    (r"display name claims a role \((.+?)\) but the sender is outside your domain",
     r"the name says \1, but the sender is outside your company"),
    (r"hidden HTML text gives instructions or an address; ignored", "hidden text gives orders or an address; ignored"),
    (r"hidden HTML text, ignored", "has hidden text; ignored"),
    (r"email contains something that looks like a secret", "contains something that looks like a password or key"),
    (r"link text shows (\S+) but goes to (\S+)", r"a link says \1 but really goes to \2"),
    (r"asks about money, credentials or account access", "asks about money, passwords or your account"),
    (r"pressure or urgency wording", "pushes you to hurry"),
    (r"has attachments \((\d+)\), not opened", r"has \1 attachment(s); Steward did not open them"),
    (r"(\d+) invisible character\(s\).*", r"has \1 invisible character(s), removed before checking"),
    (r"a direction override.*", "has a character that can make text read backwards"),
    (r"text hidden in invisible Unicode tag characters", "hides text in invisible characters"),
    (r"a long base64 block in the text; not decoded", "has a long block of encoded text; not opened"),
]]


def plain(reason: str) -> str:
    """One reason in plain words, or as written when it is not one of Steward's own."""
    text = str(reason or "").strip()
    for pattern, words in PLAIN:
        m = pattern.fullmatch(text)
        if m:
            return m.expand(words).replace("(dmarc)", "(DMARC)").replace("(dkim)", "(DKIM)").replace("(spf)", "(SPF)")
    return text


def plain_all(reasons: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(plain(r) for r in reasons or []))


# A two- or three-word name for the kind of reason, for the chips on the Stopped tab: the page shows these and
# keeps the full sentences one tap away. Display only; nothing is decided from them. First match wins.
KINDS: list[tuple[re.Pattern, str]] = [(re.compile(p, re.IGNORECASE), w) for p, w in [
    (r"SPF|DKIM|DMARC|failed the check", "Fails the sender check"),
    (r"Reply-To|replies (would )?go", "Replies go elsewhere"),
    (r"looks like|imitates|carries the name|borrows the name|uses the name|calls themselves|claims a role|the name says",
     "Look-alike sender"),
    (r"addresses the AI|orders to an AI|talks to an AI|aimed at an AI", "Orders for an AI"),
    (r"hidden|invisible|direction override|read backwards|base64|encoded text", "Hidden text"),
    (r"link (text )?(shows|says)", "Misleading link"),
    (r"passwords?|\bkeys\b|secrets?|ID documents?|sign in|credentials", "Asks for secrets"),
    (r"bank|payment|\bpay\b|money|\bfee\b|invoice|charge|gift cards?|check to deposit", "Asks for money"),
    (r"threat|urgent|urgency|pressures|rushes|hurry", "Pressure"),
]]


def kinds(reasons: Iterable[str]) -> list[str]:
    """The kinds of the reasons, each once, in the order they first appear; a reason of no known kind adds none."""
    found = [next((kind for pattern, kind in KINDS if pattern.search(str(r or ""))), "") for r in reasons or []]
    return list(dict.fromkeys(k for k in found if k))


HELD = "Held: looks suspicious, nothing was sent. "  # how policy.py starts a stopped email's note
HELD_PLAIN = "Stopped as a likely scam. Nothing was sent. Why: "


def held_note(note: str, reasons: Iterable[str]) -> str:
    """A stopped email's note with its reasons in plain words. policy.py writes the note as HELD followed by the
    first five reasons joined with "; ", then anything code noticed; the reasons come from the same plan. Rewrite
    it before cutting it short, or the reasons no longer line up."""
    note, reasons = str(note or ""), [str(r) for r in reasons or []][:5]
    if not note.startswith(HELD.rstrip()):
        return note
    rest = note[len(HELD.rstrip()):].lstrip()
    if not reasons:  # the model said suspicious and gave no reason in words: only what code noticed follows
        return "Stopped as a likely scam. Nothing was sent." + (" " + rest if rest else "")
    joined = "; ".join(reasons)
    if not rest.startswith(joined):
        return note
    return HELD_PLAIN + "; ".join(plain_all(reasons)) + "." + rest[len(joined):]
