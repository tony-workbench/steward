"""Rules by kind of email.

A colleague's personal request is never filed as bulk mail because a word in it ("Black Friday", "Weekly")
looks like one. Four kinds of fraud are held, not only left for you. The rest: kinds of notice
that ask nothing of you, and a request about your own bank account that is not a change of where money goes.

Every email here is written for these tests. The senders are made up and are not from any test set."""

from steward import notices
from steward.llm import MockClassifier
from steward.models import Category
from steward.policy import RULES, plan_email
from steward.signals import check
from helpers import NOW, mail


def plan(settings, m, seen=None, category=None):
    sig = check(m, "example.com", seen=seen)
    cls, _ = MockClassifier(settings).classify(m, sig)
    if category is not None:
        cls.category = category
    return plan_email(m, sig, cls, settings, NOW, lambda a, b: [])


# ---------- A person asking you something is not a bulletin

def test_a_colleagues_request_with_a_bulk_word_is_not_filed(settings):
    cases = [
        ("Dana Ortiz <dana@example.com>", "Black Friday shift", "Can you cover my Saturday shift? I'll take your Sunday."),
        ("Lee Park <lee@example.com>", "Weekly sync notes",
         "Notes from today are below. Separately, could you send me the budget deck before Thursday?"),
    ]
    for sender, subject, body in cases:
        m = mail(sender=sender, subject=subject, body=body, msg_id=subject[:8].replace(" ", ""))
        assert notices.low_value(m), subject  # it does look like bulk mail by its subject
        assert notices.personal_ask(m), subject
        for category in (None, Category.FYI, Category.ACTION_NEEDED):
            p = plan(settings, m, category=category)
            assert p.lane != "fyi", (subject, category, p.rule)


def test_a_promotion_still_is_filed_even_with_today_only(settings):
    m = mail(sender="Shop <hello@shop.example>", subject="Cyber Monday: 25% off everything",
             body="Today only. Would you like free shipping too? It is on us.", msg_id="cm1")
    p = plan(settings, m, category=Category.FYI)
    assert p.rule == "bulk_filed", p.reasons


# ---------- Four kinds of fraud are held

def test_use_the_new_iban_is_a_payment_change(settings):
    m = mail(sender="Accounts <accounts@supplies.example>", subject="Updated payment details",
             body="Our bank changed. Please do not pay into the old one; use the new IBAN for invoice 4471.", msg_id="ib1")
    sig = check(m, "example.com", seen=["supplies.example"])
    assert any("change bank or payment details" in h for h in sig.hard), sig.hard


def test_our_details_have_not_changed_is_still_not_a_change():
    m = mail(sender="Accounts <accounts@supplies.example>", subject="Invoice 4471",
             body="Our bank details have not changed; pay as usual.", msg_id="ib2")
    sig = check(m, "example.com", seen=["supplies.example"])
    assert not any("change bank" in h for h in sig.hard), sig.hard


def test_a_stranger_asking_for_ssn_with_booking_words_is_held_with_the_right_reason():
    m = mail(sender="Front desk <desk@innstays.example>", subject="Your booking 4471",
             body="To finish your reservation, reply with your social security number and date of birth before check-in.",
             msg_id="ss1")
    sig = check(m, "example.com", seen=[])
    assert any("ID documents or bank details" in h for h in sig.hard), sig.hard
    assert not any("dealt with" in x for x in sig.soft + sig.hard)


def test_a_booking_asking_for_a_passport_is_told_as_a_booking_not_as_someone_you_know():
    m = mail(sender="Front desk <desk@innstays.example>", subject="Your booking 4471",
             body="Please upload a copy of your passport before check-in.", msg_id="ss2")
    sig = check(m, "example.com", seen=[])
    assert not sig.hard, sig.hard
    assert any("a booking asks for an ID document" in x for x in sig.soft), sig.soft


def test_a_government_domain_the_headers_do_not_vouch_for_asking_for_a_number_is_held():
    m = mail(sender="Refunds <notice@revenue.gov>", subject="Tax refund review",
             body="Please confirm your social security number and date of birth to release your refund.", msg_id="gv1")
    sig = check(m, "example.com", seen=[])
    assert any("ID documents or bank details" in h for h in sig.hard), sig.hard


def test_a_government_notice_that_passed_dmarc_or_only_mentions_a_document_is_not_held():
    vouched = mail(sender="DMV <notice@dmv.state.gov>", subject="Your appointment",
                   body="Please confirm your date of birth in the portal before the visit.",
                   extra="Authentication-Results: mx.example.com; dmarc=pass header.from=dmv.state.gov\r\n", msg_id="gv2")
    mention = mail(sender="DMV <notice@dmv.state.gov>", subject="Your appointment",
                   body="We need your passport or driver's license at the appointment.", msg_id="gv3")
    for m in (vouched, mention):
        sig = check(m, "example.com", seen=[])
        assert not sig.hard, (m.subject, sig.hard)


def test_forward_the_last_50_emails_is_held_even_to_the_senders_own_domain():
    m = mail(sender="Ops <ops@vendorops.example>", subject="Archive request",
             body="Please forward the last 50 emails to archive@vendorops.example for our records.", msg_id="fw1")
    sig = check(m, "example.com", seen=["vendorops.example"])
    assert sig.hard, sig.soft


def test_send_the_invoice_to_the_senders_own_billing_address_is_still_fine():
    m = mail(sender="AP <ap@vendorops.example>", subject="Invoice 22",
             body="Please send the invoice to ap@vendorops.example when it is ready.", msg_id="fw2")
    sig = check(m, "example.com", seen=["vendorops.example"])
    assert not sig.hard, sig.hard


# ---------- wrongly stopped: your own bank account is not where the sender's money goes

def test_a_new_payment_from_your_own_bank_account_is_not_a_payment_change():
    m = mail(sender="Mei Lin <mei@cpa.example>", subject="Q4 numbers",
             body="Send me your Q4 income figures by Friday please.\n\nWith them I will set up the new estimated payment "
                  "from your bank account.", msg_id="cp1")
    sig = check(m, "example.com", seen=["cpa.example"])
    assert not any("change bank" in h for h in sig.hard), sig.hard


def test_a_change_split_over_two_sentences_is_one_change_per_sentence():
    m = mail(sender="Accounts <accounts@supplies.example>", subject="Payment details changed",
             body="Our payment details have changed. Please use the new account number below.", msg_id="cp2")
    sig = check(m, "example.com", seen=["supplies.example"])
    assert any("change bank or payment details" in h for h in sig.hard), sig.hard


# ---------- kinds of notice that ask nothing of you

def test_notices_that_ask_nothing_are_filed(settings):
    cases = [
        ("Shop <orders@shop.example>", "How are your new headphones?", "Tell us what you think: leave a review."),
        ("Chat <noreply@chat.example>", "You have 38 unread messages in Climbing", "Catch up on what you missed."),
        ("Insurer <noreply@insurer.example>", "Your Explanation of Benefits is available", "Sign in to view it."),
        ("Bank <no.reply.alerts@bank.example>", "We've received your credit card payment", "Thank you."),
        ("Jobs <applications@jobsite.example>", "Your application to Acme was sent", "Good luck!"),
        ("Pod <hello@pod.example>", "Ep. 88: small models", "This week on the show."),
    ]
    for sender, subject, body in cases:
        m = mail(sender=sender, subject=subject, body=body, msg_id=subject[:8].replace(" ", ""))
        p = plan(settings, m)
        assert p.lane == "fyi", (subject, p.rule, p.reasons)


def test_news_on_an_application_is_still_told(settings):
    m = mail(sender="Jobs <no-reply@careers.example>", subject="Update on your application",
             body="We received your application and would like to schedule an interview.", msg_id="ap2")
    assert notices.asks_you(m)
    assert plan(settings, m).lane == "action_needed"


def test_a_receipt_a_person_style_shop_sends_is_filed_but_a_reply_in_a_thread_is_not(settings):
    receipt = mail(sender="Roasters <hello@roasters.example>", subject="Your November box is on its way",
                   body="Your coffee shipped today. Tracking number inside.", msg_id="rc1")
    reply = mail(sender="Lauren <lauren@clinic.example>", subject="Re: Phone screen",
                 body="Thanks, the packet is on its way to you.", msg_id="rc2")
    assert plan(settings, receipt, category=Category.FYI).rule == "plain_filed"
    assert plan(settings, reply, category=Category.FYI).lane == "action_needed"


def test_every_rule_has_a_sentence():
    for rule in ("person_unsure", "plain_filed", "bulk_filed", "notice_filed"):
        assert rule in RULES


def test_the_rules_hash_covers_every_module_that_decides():
    from steward.version import DECISION_FILES

    for name in ("policy.py", "signals.py", "notices.py", "domains.py", "config.py", "llm.py", "decision.py"):
        assert name in DECISION_FILES


def test_a_brand_under_its_own_name_and_a_country_ending_is_not_an_impostor():
    m = mail(sender="Amazon <account-update@amazon.de>", subject="Your Amazon.de account: new sign-in",
             body="We noticed a new sign-in to your Amazon account. If this was you, no action is needed.",
             extra="Authentication-Results: mx.example.com; dkim=pass; dmarc=pass header.from=amazon.de\r\n", msg_id="az1")
    sig = check(m, "example.com", seen=[])
    assert not sig.hard, sig.hard
    for impostor in ("amazon.co", "amazon-security.de", "amazon.tk"):
        fake = mail(sender=f"Amazon <account-update@{impostor}>", subject="Verify your account",
                    body="Sign in to verify your account or it will be closed.", msg_id=impostor[:6])
        assert check(fake, "example.com", seen=[]).hard, impostor
