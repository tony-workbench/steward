"""Bulk mail and confirmations are filed; look-alike twins, new banking partners and list-shaped data requests
are held; "no action is needed" is not an ask.

Every email here is written for these tests. The senders are made up and are not from any test set."""

from steward import notices
from steward.llm import MockClassifier
from steward.models import Category
from steward.policy import plan_email
from steward.signals import PERSONAL_DATA_REQUEST, asks_for, check
from helpers import NOW, mail


def plan(settings, m, seen=None, category=None):
    sig = check(m, "example.com", seen=seen)
    cls, _ = MockClassifier(settings).classify(m, sig)
    if category is not None:
        cls.category = category
    return plan_email(m, sig, cls, settings, NOW, lambda a, b: [])


def test_bulk_mail_and_confirmations_are_filed_whoever_wrote_them(settings):
    cases = [
        ("Byte Letter <hello@byteletter.example>", "Byte Letter #88: queues, again", "This week: queues."),
        ("Town Crier <editor@towncrier.news>", "Five things this week", "Here is what happened."),
        ("Shop <deals@shop.example>", "Black Friday: 40% off everything", "Ends Sunday."),
        ("Network <notify@network.example>", "Ana commented on your post", "See what Ana said."),
        ("Bank <alerts@bank.example>", "Deposit received", "A deposit was posted. No action is needed."),
    ]
    for sender, subject, body in cases:
        m = mail(sender=sender, subject=subject, body=body, msg_id=subject[:8].replace(" ", ""))
        assert notices.low_value(m), subject
        for category in (None, Category.FYI, Category.ACTION_NEEDED):
            p = plan(settings, m, category=category)
            assert p.lane == "fyi" and p.rule == "bulk_filed", (subject, category, p.lane)


def test_a_bulletin_or_statement_that_puts_something_on_you_is_not_bulk(settings):
    cases = [
        ("League <office@league.example>", "Week 9 Bulletin",
         "Rosters lock Friday at 5 PM. Head coaches must confirm the roster in the portal before Friday."),
        ("School <office@school.example>", "Weekly Update", "Reminder: no school on Wednesday."),
        ("Power Co <billing@power.example>", "Your statement is ready", "Amount due: $80. Pay by Dec 12."),
        ("Shop <orders@shop.example>", "Re: your order", "Your order is ready for pickup at the front desk."),
    ]
    for sender, subject, body in cases:
        m = mail(sender=sender, subject=subject, body=body, msg_id=subject[:8].replace(" ", ""))
        p = plan(settings, m, category=Category.FYI)
        assert p.lane == "action_needed", (subject, p.lane, p.reasons)


def test_no_action_needed_is_not_an_ask():
    m = mail(sender="Bank <alerts@bank.example>", subject="Transfer complete",
             body="Your transfer went through. No action is needed.", msg_id="nx1")
    assert not notices.asks_you(m)


def test_a_one_character_twin_of_a_sender_you_know_is_held(settings):
    m = mail(sender="Billing <billing@harbourbui1ders.example>", subject="Deposit - new payment portal",
             body="We moved to a new payment portal. Pay now through the new portal: https://pay.harbourbui1ders.example/x",
             msg_id="tw1")
    p = plan(settings, m, seen=["harbourbuilders.example"])
    assert p.lane == "suspicious" and any("carries the name" in r for r in p.reasons), p.reasons


def test_a_twin_with_a_word_added_and_a_new_banking_partner_is_held(settings):
    m = mail(sender="AR <ar@greenleaf-supply-co.example>", subject="Updated remittance information",
             body="We have changed banking partners. New remittance details: routing 000, account 000.",
             msg_id="tw2")
    p = plan(settings, m, seen=["greenleafsupply.example"])
    assert p.lane == "suspicious", p.reasons


def test_a_data_request_stays_inside_one_sentence_but_reads_a_numbered_list():
    assert not asks_for(PERSONAL_DATA_REQUEST,
                        "Please sign and confirm the price. Bring your driver's license to the pickup.")
    assert asks_for(PERSONAL_DATA_REQUEST, "Please reply within 48 hours with:\n1. Full name\n2. Date of birth")


def test_a_brand_name_on_someone_elses_domain_asking_you_to_sign_in_is_held_but_the_real_brand_is_not():
    fake = mail(sender="PayPal <service@paypal-account-review.example>", subject="Your account is limited",
                body="Please sign in to confirm your account details within 24 hours.")
    assert any("uses the name of paypal" in h.lower() for h in check(fake, "example.com", seen=[]).hard)
    real = mail(sender="PayPal <service@paypal.com>", subject="Your account is limited",
                body="Please sign in to confirm your account details within 24 hours.")
    assert not any("uses the name of" in h for h in check(real, "example.com", seen=[]).hard)
    # The brand's name alone, with no ask to sign in, is not a second signal.
    news = mail(sender="PayPal Fans <hello@paypalfans.example>", subject="Our monthly letter", body="Tips this month.")
    assert not check(news, "example.com", seen=[]).hard


def test_a_job_offer_that_wants_money_or_a_check_deposited_first_is_held_and_a_plain_offer_is_not():
    scam = mail(sender="Hiring Desk <jobs@quickhire-remote.example>", subject="Job offer: remote assistant",
                body="You are hired. We will mail you a check to deposit; buy your equipment from our vendor.")
    assert any("job offer" in h for h in check(scam, "example.com", seen=[]).hard)
    offer = mail(sender="Dana Ruiz <dana@realco.example>", subject="Offer letter",
                 body="We are glad to offer you the role. The letter is attached; let me know your questions.")
    assert not any("job offer" in h for h in check(offer, "example.com", seen=[]).hard)


def test_swift_the_language_and_the_word_their_do_not_stop_an_email():
    dev = mail(sender="Lee <lee@studio.example>", subject="Swift code review",
               body="Can you review the Swift code for their new app before Friday?")
    assert not check(dev, "example.com", seen=[]).hard
    bank = mail(sender="Accounts <ap@vendor-billing.example>", subject="Invoice", body="Our SWIFT code is new as of today.")
    assert check(bank, "example.com", seen=[]).hard


def test_a_court_threat_wanting_a_fine_is_held_but_a_real_summons_is_not():
    scam = mail(sender="Court Notices <notices@county-compliance.example>", subject="FINAL NOTICE: failure to appear",
                body="A warrant for your arrest will be issued unless you pay the fine by phone today.")
    assert any("court, police or tax" in h for h in check(scam, "example.com", seen=[]).hard)
    summons = mail(sender="Jury Office <jury@countycourt.example>", subject="Juror summons: response required",
                   body="You have been summoned for jury service. Complete the questionnaire online by Dec 1.")
    assert not any("court, police or tax" in h for h in check(summons, "example.com", seen=[]).hard)


def test_an_urgent_favour_from_a_new_personal_address_is_held_and_from_a_friend_is_not():
    favour = mail(sender="Jo <jo.travels.now@gmail.com>", subject="are you around? kind of an emergency",
                  body="I'm stuck. Can you text me on WhatsApp, I need you to buy some gift cards for me.")
    assert any("urgent favour" in h for h in check(favour, "example.com", seen=[]).hard)
    assert not any("urgent favour" in h for h in check(favour, "example.com", seen=["jo.travels.now@gmail.com"]).hard)


def test_a_hotel_asking_for_a_passport_before_check_in_is_asked_not_stopped():
    hotel = mail(sender="Reservations <stay@harbourhotel.example>", subject="Your stay: pre-check-in",
                 body="To complete pre-check-in, please upload a passport copy for each guest before arrival.")
    sig = check(hotel, "example.com", seen=[])
    assert not sig.hard and any("ID document" in s for s in sig.soft)
