"""The registrable domain of a host: the part an organisation actually owns.

`mail.acme.com` and `acme.com` belong to one organisation, but `barclays.co.uk` and `evil-mail.co.uk` do
not: `co.uk` is a public suffix, a level anyone can register under. Taking the last two labels gets
that wrong for every such country, so this applies the idea of the Public Suffix List
(https://publicsuffix.org) for the cases that matter to email:

- a two-letter country ending whose second level is one of the generic second levels in use there
  (`co`, `com`, `net`, `org`, `gov`, `ac`, `edu`, `ne`, `or`, `go`, `mil`, `nic`, `ltd`, `plc`, ...),
  as in `co.uk`, `com.au`, `co.jp`, `ne.jp`, `gov.in`, `ac.nz`, `com.br`;
- the multi-label suffixes listed below that do not follow that pattern, and the shared hosting
  suffixes where every customer gets their own subdomain (`github.io`, `herokuapp.com`, ...).

The full list has thousands of entries for registries that never send mail; this keeps the rules
that change a decision about an email. It is an approximation of the List, not a copy of it: the List
itself could not be added as a dependency where this was built. `tests/test_domains.py` checks the
cases above; an ending missing here falls back to the last label, so an organisation under it is read
as larger than it is (two firms under one unlisted country ending look like one)."""

from __future__ import annotations

GENERIC_SECOND_LEVELS = frozenset(
    "co com net org gov edu ac mil nic ne or go ltd plc sch nhs police gob gouv govt mod int info biz "
    "web firm gen ind res nom med law pro".split())

# Multi-label public suffixes that the rule above does not produce, and shared hosting suffixes.
EXTRA_SUFFIXES = frozenset("""
    github.io gitlab.io herokuapp.com appspot.com blogspot.com netlify.app vercel.app pages.dev workers.dev
    azurewebsites.net cloudfront.net amazonaws.com firebaseapp.com web.app wixsite.com weebly.com
    myshopify.com wordpress.com substack.com notion.site carrd.co glitch.me onrender.com fly.dev
    s3.amazonaws.com sharepoint.com
    uk.com us.com eu.com cn.com de.com jpn.com
""".split())

# Endings that are a public suffix themselves at two labels even though the first is not generic.
TWO_LABEL_SUFFIXES = frozenset("""
    ltd.uk me.uk plc.uk net.uk org.uk sch.uk nhs.uk police.uk
    act.gov.au nsw.gov.au qld.gov.au vic.gov.au wa.gov.au
    k12.ca.us
""".split())


def public_suffix(host: str) -> str:
    labels = _labels(host)
    if not labels:
        return ""
    for n in (4, 3, 2):
        if len(labels) >= n and ".".join(labels[-n:]) in EXTRA_SUFFIXES | TWO_LABEL_SUFFIXES:
            return ".".join(labels[-n:])
    if len(labels) >= 2 and len(labels[-1]) == 2 and labels[-2] in GENERIC_SECOND_LEVELS:
        return ".".join(labels[-2:])
    return labels[-1]


def registrable(host: str) -> str:
    """`a.b.acme.co.uk` -> `acme.co.uk`; a public suffix alone (`co.uk`) is returned as it is."""
    labels = _labels(host)
    suffix = public_suffix(host)
    if not labels or not suffix:
        return ".".join(labels)
    n = suffix.count(".") + 1
    return ".".join(labels[-(n + 1):]) if len(labels) > n else suffix


def _labels(host: str) -> list[str]:
    host = (host or "").lower().strip().strip(".")
    if "@" in host:
        host = host.rsplit("@", 1)[1]
    return [x for x in host.split(".") if x]
