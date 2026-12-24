"""The short kind of each reason an email was stopped, shown as chips on the Stopped tab (plainwords.py)."""


def test_each_reason_has_a_short_kind_for_the_stopped_tab():
    from steward.plainwords import kinds, plain_all

    exact = ["Reply-To goes to another domain (gmail.com)", "asks for keys, tokens, passwords or config files to be sent",
             "asks to change bank or payment details; check by phone before paying anything",
             "text addresses the AI or asks it to send data elsewhere", "something the model wrote in its own words"]
    want = ["Replies go elsewhere", "Asks for secrets", "Asks for money", "Orders for an AI"]
    assert kinds(exact) == want and kinds(plain_all(exact)) == want  # the same kinds from either wording
    assert kinds(["Reply-To goes to another domain (a.example)", "Reply-To goes to another domain (b.example)"]) == ["Replies go elsewhere"]
