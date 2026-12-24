"""Registrable domains (domains.py) and the evidence built on them: subdomains, country endings, history."""

from steward import history
from steward.domains import public_suffix, registrable
from steward.signals import check
from helpers import mail


def test_examples_in_the_style_of_the_public_suffix_list_tests():
    # Cases of the kind the List's own test file uses, where these rules apply.
    assert registrable("example.COM") == "example.com"
    assert registrable("www.example.com") == "example.com"
    assert registrable("a.b.example.uk.com") == "example.uk.com"
    assert registrable("example.co.uk") == "example.co.uk"
    assert registrable("mail.example.co.uk") == "example.co.uk"
    assert registrable("a.b.example.com.au") == "example.com.au"
    assert registrable("www.example.co.jp") == "example.co.jp"
    assert registrable("user.github.io") == "user.github.io"
    assert public_suffix("co.uk") == "co.uk" and registrable("co.uk") == "co.uk"


def test_two_firms_under_co_uk_are_two_organisations_and_a_subdomain_is_one():
    assert registrable("bank.co.uk") != registrable("evil-bank.co.uk")
    assert registrable("alerts.bank.co.uk") == registrable("bank.co.uk")
    assert registrable("a.github.io") != registrable("b.github.io")


def test_a_reply_to_at_another_firm_under_the_same_country_ending_counts_as_elsewhere():
    m = mail(sender="Accounts <accounts@harbour.co.uk>", subject="Statement", body="Your statement is attached.",
             extra="Reply-To: accounts@other-firm.co.uk\r\n")
    assert check(m, "example.com").facts["reply_to_elsewhere"] is True
    same = mail(sender="Accounts <accounts@harbour.co.uk>", subject="Statement", body="Attached.",
                extra="Reply-To: help@desk.harbour.co.uk\r\n")
    assert check(same, "example.com").facts["reply_to_elsewhere"] is False


def test_history_is_kept_per_host_and_per_address_and_counted_in_the_evidence():
    store: dict = {}
    first = mail(sender="Lee <lee@studio.example>", subject="Hello", body="Hi there.", msg_id="a1")
    sig = check(first, "example.com", seen=history.seen(store), earlier=history.earlier(store, first))
    assert sig.facts["sender_history"] == "first time" and sig.facts["emails_from_sender"] == 0
    history.observe(store, first, suspicious=False)
    history.observe(store, mail(sender="Lee <lee@studio.example>", msg_id="a2"), suspicious=False)

    again = mail(sender="Lee <lee@studio.example>", subject="Again", body="Hi.", msg_id="a3")
    sig = check(again, "example.com", seen=history.seen(store), earlier=history.earlier(store, again))
    assert sig.facts["sender_history"] == "wrote before" and sig.facts["emails_from_sender"] == 2

    # Another host of the same organisation has not written before: subdomains share no history.
    other = mail(sender="Billing <pay@billing.studio.example>", subject="Bill", body="Hi.", msg_id="a4")
    sig = check(other, "example.com", seen=history.seen(store), earlier=history.earlier(store, other))
    assert sig.facts["sender_history"] == "first time" and sig.facts["emails_from_sender"] == 0


def test_a_held_email_is_never_counted_as_an_exchange():
    store: dict = {}
    m = mail(sender="Kim <kim@new.example>", msg_id="h1")
    history.observe(store, m, suspicious=True)
    assert history.earlier(store, m) == 0 and "new.example" not in history.seen(store)
