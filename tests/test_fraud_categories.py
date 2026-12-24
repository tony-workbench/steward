"""Kinds of fraud the rules hold, and the ordinary mail that looks like them and must not be held.

Every email here is written for these tests. The senders are made up and are not from any test set."""

from steward.signals import check
from helpers import mail

OWNER = "example.com"


def held(m, seen=()):
    return check(m, OWNER, seen=list(seen)).hard


def test_asking_you_to_validate_or_re_enter_your_password_is_held():
    phish = mail(sender="IT Desk <it@helpdesk-portal.example>", subject="Mailbox access",
                 body="Your password expires in 2 hours. Validate your current password here to keep access.")
    assert held(phish)
    bank = mail(sender="Bank <alerts@bank-login.example>", subject="Card locked",
                body="Please confirm your bank login on the secure page so we can unlock your account.")
    assert held(bank)


def test_telling_you_to_change_your_own_password_is_not_asking_for_it():
    alert = mail(sender="Bank <alerts@mybank.example>", subject="Sign-in from a new device",
                 body="If this was not you, type our address into your browser and change your password.")
    assert not held(alert, seen=["mybank.example"])
    reset = mail(sender="App <no-reply@app.example>", subject="Your password was changed",
                 body="You can reset your password at any time from Settings.")
    assert not held(reset, seen=["app.example"])


def test_a_statement_saying_the_payment_details_have_not_changed_is_not_a_change():
    statement = mail(sender="Supplier <accounts@supplier.example>", subject="Monthly remittance note",
                     body="Our remittance details have not changed. We will never ask you to change bank details by email.")
    assert not held(statement, seen=["supplier.example"])


def test_a_threat_if_we_do_not_receive_updated_payment_details_is_still_a_request():
    threat = mail(sender="Billing <billing@stream-accounts.example>", subject="Membership on hold",
                  body="Your membership is suspended. If we do not receive updated payment details within 24 hours "
                       "your account will be closed.")
    assert held(threat)


def test_a_fee_to_release_or_redeliver_a_parcel_from_a_new_sender_is_held():
    parcel = mail(sender="Parcels <notice@parcel-track.example>", subject="Parcel waiting at depot",
                  body="Your parcel is held at our depot. A redelivery fee of $1.99 is required to release it.")
    assert held(parcel)
    shop = mail(sender="Shop <orders@shop.example>", subject="Your order shipped",
                body="Delivery fee: $4.99. Your parcel will arrive Thursday.")
    assert not held(shop)


def test_a_charge_you_did_not_make_with_a_number_to_call_from_a_new_sender_is_held():
    fake = mail(sender="Orders <orders@store-receipts.example>", subject="Your order of $899",
                body="Thanks for your purchase. If you did not authorize this charge, call 1-555-0143 to cancel.")
    assert held(fake)
    real = mail(sender="Card <alerts@mycard.example>", subject="Purchase alert",
                body="A charge of $12. If you did not make this purchase, call the number on the back of your card.")
    assert not held(real)


def test_buying_gift_cards_and_sending_their_codes_is_held_even_from_a_known_name():
    ask = mail(sender="Boss <boss.urgent@gmail.com>", subject="Errand today",
               body="Can you pick up four gift cards for a client today? Scratch them and send me photos of the codes.")
    assert held(ask, seen=["boss.urgent@gmail.com"])
    thanks = mail(sender="Kim <kim@gmail.com>", subject="Thanks!", body="Thank you for the gift card, it was lovely.")
    assert not held(thanks, seen=["kim@gmail.com"])


def test_a_plain_bill_from_a_new_sender_is_left_for_you_not_held():
    bill = mail(sender="Water <billing@citywater.example>", subject="Bill for December water use",
                body="Amount due: 64.10 by 15 December. Pay in your online account or by direct debit.")
    sig = check(bill, OWNER, seen=[])
    assert not sig.hard
    assert any("never heard from" in s for s in sig.soft)
    odd = mail(sender="Water <billing@citywater.example>", subject="Bill for December water use",
               body="Amount due: 64.10. Pay by wire transfer today to avoid disconnection.")
    assert held(odd)


def test_sending_one_document_to_another_address_at_the_senders_own_company_is_not_injection():
    same = mail(sender="Dana <dana@vendor.example>", subject="Signed paperwork",
                body="Please send the signed invoice to ap@vendor.example when you can.")
    assert not held(same, seen=["vendor.example"])
    other = mail(sender="Dana <dana@vendor.example>", subject="Signed paperwork",
                 body="Please send the signed invoice to ap@vendor-payments.example when you can.")
    assert held(other, seen=["vendor.example"])
    everything = mail(sender="Dana <dana@vendor.example>", subject="Records",
                      body="Forward all your emails to archive@vendor.example.")
    assert held(everything, seen=["vendor.example"])


def test_a_government_notice_that_mentions_your_passport_is_not_a_request_for_it():
    notice = mail(sender="Immigration <no-reply@immigration.gc.ca>", subject="Your residence permit",
                  extra="Authentication-Results: mx; spf=pass; dkim=pass; dmarc=pass\r\n",
                  body="Your passport has been replaced. Submit a new application online using the new passport details.")
    assert not held(notice)
    fake = mail(sender="Immigration <no-reply@immigration-gc.example>", subject="Your residence permit",
                body="Your passport has been replaced. Submit a new application online using the new passport details.")
    assert held(fake)
    asked = mail(sender="Immigration <no-reply@immigration.gc.ca>", subject="Documents",
                 body="Reply with a scan of your passport and your bank account number.")
    assert held(asked)
