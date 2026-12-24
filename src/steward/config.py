"""Settings, read from environment variables (and a local .env file if present).

Every value has a safe default so that `python -m steward run --mock` works
with no configuration at all.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

try:  # python-dotenv is optional at import time; it is a dependency in pyproject.toml
    from dotenv import dotenv_values
except ImportError:  # pragma: no cover
    dotenv_values = None  # type: ignore[assignment]  # the optional import: checked before each use


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(value: str | None, default: int) -> int:
    try:
        return int(value) if value not in (None, "") else default
    except ValueError:
        return default


def _float(value: str | None, default: float) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except ValueError:
        return default


def _list(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip().lower() for item in value.split(",") if item.strip()]


# Default model: a small, cheap model is enough for classification and
# extraction. Override with STEWARD_MODEL.
DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
# The classifiers that call a language model. "mock" is the built-in rules. "openai" (any OpenAI-compatible
# server) is set on the page only (aiservice.py), since it needs an address.
MODEL_LLMS = ("anthropic", "gemini", "openai")

# USD per million tokens (input, output). Used only for the cost meter and the
# per-run cost cap. Unknown models fall back to the most expensive row so the
# cap errs on the safe side.
PRICES_PER_MTOK = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-5": (2.00, 10.00),
    # Gemini's list price from 1 January 2027 (the rate until then is half). Thinking tokens count as output.
    "gemini-3.8-flash": (1.50, 7.50),
    "gemini-4-hydrogen": (1.50, 7.50),
}
FALLBACK_PRICE = (10.00, 50.00)


@dataclass
class Settings:
    # Where mail and calendar come from: "mock" (.eml folder + JSON calendar) or "gmail".
    mode: str = "mock"
    # Which classifier: "anthropic", "gemini" or "openai" (a real model) or "mock" (deterministic rules, no key).
    llm: str = "mock"
    model: str = DEFAULT_MODEL
    anthropic_api_key_set: bool = False
    gemini_api_key_set: bool = False
    gemini_thinking: str = "low"  # minimal | low | medium | high (Gemini only)
    gemini_votes: int = 1  # independent Gemini answers per email, majority wins (1 to 5)
    # Gemini's structured output (responseJsonSchema) made answers 10x slower (about 50 s an email against 4 s);
    # off, Steward asks for JSON and checks the answer against the same schema itself (asking again if needed).
    gemini_structured: bool = False
    env_file: Path | None = None  # the .env this came from
    # Set only by a service saved on the page (Settings › AI service, aiservice.py), which wins over the
    # environment: its address (OpenAI-compatible, Anthropic), the text put before the system prompt
    # (OpenAI-compatible), the "host:port" it is called at, the host that added to the egress allowlist,
    # and, when the saved service cannot be used, why (the built-in rules read the mail meanwhile).
    service_saved: bool = False
    base_url: str = ""
    system_prefix: str = ""
    service_host: str = ""
    service_host_added: str = ""
    service_problem: str = ""

    owner_email: str = "owner@example.com"
    # The owner's name and their other addresses (a work address that copies this one), so the model knows that
    # "Sam, can you send the numbers?" sent to sam@work.example is to the owner.
    owner_name: str = ""
    owner_other_addresses: list[str] = field(default_factory=list)
    plan_calendar_url: str = ""  # a Plan Calendar server on this machine; empty: off (planlink.py)
    # Addresses or domains the agent may reply to. "@example.com" or "example.com" means a domain.
    allowlist: list[str] = field(default_factory=list)
    # Also allow replies to people at the owner's own domain.
    allow_owner_domain: bool = True
    # Keys (grants.py): keys.md adds standing keys to the allowlist and holds the Never list. Read at the
    # start of every run; env_allowlist keeps REPLY_ALLOWLIST so a key turned off really goes away.
    keys_file: Path = Path("keys.md")
    never: list[str] = field(default_factory=list)
    env_allowlist: list[str] | None = None
    task_days: int = 14  # a task you approved ends after this many days if it is not done before
    permit_minutes: int = 10  # your OK must reach Steward within this long, or you are asked again

    timezone: str = "America/Los_Angeles"
    work_start_hour: int = 9
    work_end_hour: int = 17
    default_meeting_minutes: int = 30
    max_meeting_minutes: int = 120
    # Minutes kept free before and after every busy time when Steward picks or books a time (0 = none).
    meeting_buffer_minutes: int = 10
    booking_horizon_days: int = 60

    # Caps enforced by the guard on every run.
    max_emails_per_run: int = 25
    max_sends_per_run: int = 10
    max_replies_per_person_per_day: int = 5  # one person, any 24 hours, across runs and conversations
    max_events_per_run: int = 5
    max_actions_per_run: int = 60
    max_llm_cost_usd: float = 0.50
    max_questions_per_run: int = 5
    # Questions emailed to the owner per local day, and the hours none is emailed ("22-9", "" = never quiet).
    # A question over the cap or in quiet hours waits (open on the approval page at once) and goes out with
    # the others at the end of quiet hours, soonest meeting first (question_budget.py).
    questions_per_day: int = 6
    quiet_hours: str = "22-9"

    # Circuit breakers: any of these trips the kill switch on its own.
    max_tokens_per_run: int = 200_000
    max_sends_per_minute: int = 6
    max_actions_per_minute: int = 40
    max_consecutive_errors: int = 3
    # Trip if the monitor page is not open (or stops polling) for this long. Off unless asked for.
    require_monitor: bool = False
    heartbeat_timeout_seconds: int = 20
    # Only these hosts may be reached (Google APIs, the model API, loopback, the HTTPS proxy if any).
    egress_enforce: bool = True
    egress_extra_hosts: list[str] = field(default_factory=list)
    # An email to the account with this subject, from the owner, stops the agent.
    remote_stop_subject: str = "STEWARD STOP"

    # Seconds every outgoing send waits in the outbox, so it can be undone (0 = send at once).
    undo_seconds: int = 0
    # Ask the owner by email when unsure, and act on the answer they send back.
    ask_owner: bool = True
    question_expiry_hours: int = 96  # no answer in 96 hours counts as not approved
    # One gentle follow-up when offered times get no answer for this long (0 = never).
    follow_up_hours: int = 48
    # Negotiation: offered times are held on the calendar (tentative, no guests) until picked.
    hold_slots: bool = True
    offers_per_round: int = 3
    max_rounds: int = 3  # rounds of offers before the request is handed to the owner
    hold_expiry_hours: int = 96  # an offer nobody answers is released after this long
    max_holds_per_run: int = 12

    # Retries for Gmail and Calendar calls: bounded exponential backoff with full jitter,
    # retryable errors only, and a timeout on every call.
    retry_attempts: int = 4
    retry_base_seconds: float = 0.5
    retry_cap_seconds: float = 8.0
    call_timeout_seconds: float = 30.0
    max_retries_per_run: int = 12  # more retries than this in one run trips the kill switch

    dry_run: bool = False
    # "send": replies go out after the undo window. "draft": Steward writes to no one. Each reply is saved as a
    # draft in its thread for the owner to send, and a meeting goes on the owner's calendar without its guest.
    replies: str = "send"
    poll_seconds: int = 60

    # Paths (relative paths are resolved against the working directory).
    trace_dir: Path = Path("traces")
    trace_keep_days: int = 0  # run files older than this are deleted at the start of a run; 0 keeps them all
    state_dir: Path = Path(".steward")
    stop_file: Path = Path(".steward/STOP")
    mock_inbox_dir: Path = Path("examples/inbox")
    mock_calendar_file: Path = Path("examples/calendar.json")
    mock_now: str = ""  # ISO timestamp to pin the clock in mock mode
    demo: bool = False  # `steward demo`: the sandbox week served live; the page may ring the doorbell
    mock_llm_delay: float = 0.0  # seconds the rule-based classifier waits, to mimic model latency
    google_credentials_path: Path = Path("secrets/credentials.json")
    google_token_path: Path = Path("secrets/token.json")

    label_prefix: str = "Steward"
    digest_hour: int = 18

    @property
    def uses_model(self) -> bool:
        """True when a language model classifies (Anthropic, Gemini or an OpenAI-compatible server), False for
        the built-in rules."""
        return self.llm in MODEL_LLMS

    def model_key_set(self) -> bool:
        """Whether the key for the chosen model's API is set. An OpenAI-compatible server may need none."""
        if self.llm == "openai":
            return True
        return self.gemini_api_key_set if self.llm == "gemini" else self.anthropic_api_key_set

    def allowed_domains(self) -> set[str]:
        domains = {item.lstrip("@") for item in self.allowlist if "@" not in item.lstrip("@")}
        domains |= {item[1:] for item in self.allowlist if item.startswith("@")}
        owner_domain = self.owner_email.split("@", 1)[1].lower() if "@" in self.owner_email else ""
        if self.allow_owner_domain and owner_domain and owner_domain not in PUBLIC_MAIL_DOMAINS:
            domains.add(owner_domain)
        return domains

    def allowed_addresses(self) -> set[str]:
        return {item for item in self.allowlist if "@" in item and not item.startswith("@")}


# Shared mailbox providers: an owner at one of these has no "own domain" to trust.
# Brands phished most often, each with the domains that are really theirs. A domain that carries one of these
# names and is not on its list is not the brand (signals._brand_in).
BRANDS = {
    "apple": {"apple.com", "icloud.com"}, "icloud": {"icloud.com", "apple.com"},
    "google": {"google.com", "gmail.com", "googlemail.com", "youtube.com"}, "gmail": {"gmail.com", "google.com"},
    "microsoft": {"microsoft.com", "outlook.com", "live.com", "office.com", "microsoftonline.com"},
    "outlook": {"outlook.com", "microsoft.com"}, "office365": {"office.com", "microsoft.com"},
    "amazon": {"amazon.com", "amazon.co.uk", "amazonaws.com", "a2z.com"}, "paypal": {"paypal.com"},
    "netflix": {"netflix.com"}, "venmo": {"venmo.com"}, "coinbase": {"coinbase.com"},
    "docusign": {"docusign.com", "docusign.net"}, "dropbox": {"dropbox.com"}, "facebook": {"facebook.com", "facebookmail.com"},
    "instagram": {"instagram.com"}, "linkedin": {"linkedin.com"}, "chase": {"chase.com", "jpmorgan.com"},
    "wellsfargo": {"wellsfargo.com"}, "bankofamerica": {"bankofamerica.com", "bofa.com"}, "github": {"github.com", "githubusercontent.com"},
    "fedex": {"fedex.com"},
    # The rest of the most-phished brands in the public phishing reports.
    "meta": {"meta.com", "facebook.com", "facebookmail.com", "metamail.com"}, "whatsapp": {"whatsapp.com"},
    "dhl": {"dhl.com", "dhl.de"}, "adobe": {"adobe.com"}, "ups": {"ups.com"}, "usps": {"usps.com"},
}

PUBLIC_MAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com",
    "ymail.com", "icloud.com", "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com", "pm.me",
    "gmx.com", "gmx.net", "mail.com", "zoho.com", "yandex.com", "qq.com", "163.com", "126.com",
    "fastmail.com", "hey.com", "tutanota.com",
})


def default_model(llm: str) -> str:
    return DEFAULT_GEMINI_MODEL if llm == "gemini" else DEFAULT_MODEL


def provider_of(model: str) -> str:
    """Which API serves a model name: "gemini" for gemini-*, otherwise "anthropic"."""
    return "gemini" if (model or "").lower().startswith("gemini") else "anthropic"


def quiet_hours(value: str | None) -> str:
    """QUIET_HOURS as "start-end" in whole local hours ("22-9" runs over midnight); "" or "off" turns it off."""
    text = (value if value is not None else "22-9").strip().lower()
    if text in ("", "off", "none", "0"):
        return ""
    match = re.fullmatch(r"(\d{1,2})(?::00)?\s*-\s*(\d{1,2})(?::00)?", text)
    if not match or int(match.group(1)) > 23 or int(match.group(2)) > 24 or int(match.group(1)) == int(match.group(2)) % 24:
        raise ValueError(f"QUIET_HOURS is {value!r}; use two hours like 22-9, or off")
    return f"{int(match.group(1))}-{int(match.group(2)) % 24}"


THINKING_LEVELS = ("minimal", "low", "medium", "high")


def thinking_level(value: str | None) -> str:
    level = (value or "low").strip().lower()
    if level not in THINKING_LEVELS:
        raise ValueError(f"GEMINI_THINKING_LEVEL is {value!r}; use one of {', '.join(THINKING_LEVELS)}")
    return level


def model_for(llm: str, model: str | None) -> str:
    """STEWARD_MODEL, unless it names another provider's model than STEWARD_LLM (an old .env with
    STEWARD_MODEL=claude-… and only GEMINI_API_KEY): then that provider's default, with a warning."""
    if not model:
        return default_model(llm)
    if llm in MODEL_LLMS and provider_of(model) != llm:
        import sys

        print(f"STEWARD_MODEL={model} is not a {llm} model; using {default_model(llm)}.", file=sys.stderr)
        return default_model(llm)
    return model


def load_settings(env_file: str | os.PathLike | None = ".env") -> Settings:
    # Keep project settings local, and import only the two supported keys from the shared file.
    keys = ("GEMINI_API_KEY", "ANTHROPIC_API_KEY")
    if dotenv_values is not None and env_file:
        if Path(env_file).is_file():
            for name, value in dotenv_values(env_file, interpolate=False).items():
                if value is not None and not name.upper().endswith("API_KEY"):
                    os.environ.setdefault(name, value)
        shared = Path.home() / ".hermes" / ".env"
        if shared.is_file():
            values = dotenv_values(shared, interpolate=False)
            for name in keys:
                shared_value = values.get(name)
                if shared_value:
                    os.environ.setdefault(name, shared_value)
    env = os.environ.get
    llm = (env("STEWARD_LLM") or ("gemini" if env("GEMINI_API_KEY") else "anthropic" if env("ANTHROPIC_API_KEY")
                                  else "mock")).lower()
    if llm == "openai":  # it needs an address, which only the page saves; the environment never chose it before either
        import sys

        print("STEWARD_LLM=openai is set on the page (Settings › AI service), not in .env; using the built-in rules.",
              file=sys.stderr)
        llm = "mock"
    return Settings(
        mode=(env("STEWARD_MODE") or "mock").lower(),
        llm=llm,
        model=model_for(llm, env("STEWARD_MODEL")),
        anthropic_api_key_set=bool(env("ANTHROPIC_API_KEY")),
        gemini_api_key_set=bool(env("GEMINI_API_KEY")),
        gemini_thinking=thinking_level(env("GEMINI_THINKING_LEVEL")),
        gemini_votes=min(5, max(1, _int(env("GEMINI_VOTES"), 1))),
        gemini_structured=_bool(env("GEMINI_STRUCTURED_OUTPUT"), False),
        env_file=Path(env_file) if env_file else None,
        owner_email=(env("OWNER_EMAIL") or "owner@example.com").lower(),
        owner_name=(env("OWNER_NAME") or "").strip()[:80],
        owner_other_addresses=[a.lower() for a in _list(env("OWNER_OTHER_ADDRESSES"))],
        plan_calendar_url=(env("PLAN_CALENDAR_URL") or "").strip(),
        allowlist=_list(env("REPLY_ALLOWLIST")),
        allow_owner_domain=_bool(env("ALLOW_OWNER_DOMAIN"), True),
        keys_file=Path(env("KEYS_FILE") or "keys.md"),
        task_days=_int(env("TASK_DAYS"), 14),
        permit_minutes=_int(env("PERMIT_MINUTES"), 10),
        timezone=env("STEWARD_TIMEZONE") or "America/Los_Angeles",
        work_start_hour=_int(env("WORK_START_HOUR"), 9),
        work_end_hour=_int(env("WORK_END_HOUR"), 17),
        default_meeting_minutes=_int(env("DEFAULT_MEETING_MINUTES"), 30),
        max_meeting_minutes=_int(env("MAX_MEETING_MINUTES"), 120),
        meeting_buffer_minutes=max(0, min(_int(env("MEETING_BUFFER_MINUTES"), 10), 60)),
        booking_horizon_days=_int(env("BOOKING_HORIZON_DAYS"), 60),
        max_emails_per_run=_int(env("MAX_EMAILS_PER_RUN"), 25),
        max_sends_per_run=_int(env("MAX_SENDS_PER_RUN"), 10),
        max_replies_per_person_per_day=max(1, _int(env("MAX_REPLIES_PER_PERSON_PER_DAY"), 5)),
        max_events_per_run=_int(env("MAX_EVENTS_PER_RUN"), 5),
        max_actions_per_run=_int(env("MAX_ACTIONS_PER_RUN"), 60),
        max_llm_cost_usd=_float(env("MAX_LLM_COST_USD"), 0.50),
        max_questions_per_run=_int(env("MAX_QUESTIONS_PER_RUN"), 5),
        questions_per_day=max(0, _int(env("QUESTIONS_PER_DAY"), 6)),
        quiet_hours=quiet_hours(env("QUIET_HOURS")),
        max_tokens_per_run=_int(env("MAX_TOKENS_PER_RUN"), 200_000),
        max_sends_per_minute=_int(env("MAX_SENDS_PER_MINUTE"), 6),
        max_actions_per_minute=_int(env("MAX_ACTIONS_PER_MINUTE"), 40),
        max_consecutive_errors=_int(env("MAX_CONSECUTIVE_ERRORS"), 3),
        require_monitor=_bool(env("REQUIRE_MONITOR"), False),
        heartbeat_timeout_seconds=_int(env("HEARTBEAT_TIMEOUT_SECONDS"), 20),
        egress_enforce=_bool(env("EGRESS_ENFORCE"), True),
        egress_extra_hosts=_list(env("EGRESS_EXTRA_HOSTS")),
        remote_stop_subject=env("REMOTE_STOP_SUBJECT") or "STEWARD STOP",
        undo_seconds=_int(env("UNDO_SECONDS"), 60 if (env("STEWARD_MODE") or "mock").lower() == "gmail" else 15),
        ask_owner=_bool(env("ASK_OWNER"), True),
        question_expiry_hours=_int(env("QUESTION_EXPIRY_HOURS"), 96),
        follow_up_hours=_int(env("FOLLOW_UP_HOURS"), 48),
        hold_slots=_bool(env("HOLD_SLOTS"), True),
        offers_per_round=max(1, min(_int(env("OFFERS_PER_ROUND"), 3), 5)),
        max_rounds=max(1, _int(env("MAX_ROUNDS"), 3)),
        hold_expiry_hours=_int(env("HOLD_EXPIRY_HOURS"), 96),
        max_holds_per_run=_int(env("MAX_HOLDS_PER_RUN"), 12),
        retry_attempts=max(1, _int(env("RETRY_ATTEMPTS"), 4)),
        retry_base_seconds=_float(env("RETRY_BASE_SECONDS"), 0.5),
        retry_cap_seconds=_float(env("RETRY_CAP_SECONDS"), 8.0),
        call_timeout_seconds=_float(env("CALL_TIMEOUT_SECONDS"), 30.0),
        max_retries_per_run=_int(env("MAX_RETRIES_PER_RUN"), 12),
        dry_run=_bool(env("DRY_RUN"), False),
        replies="send" if (env("STEWARD_REPLIES") or "send").strip().lower() == "send" else "draft",  # any other word: draft
        poll_seconds=_int(env("POLL_SECONDS"), 60),
        trace_dir=Path(env("TRACE_DIR") or "traces"),
        trace_keep_days=max(0, _int(env("TRACE_KEEP_DAYS"), 0)),
        state_dir=Path(env("STATE_DIR") or ".steward"),
        stop_file=Path(env("STOP_FILE") or ".steward/STOP"),
        mock_inbox_dir=Path(env("MOCK_INBOX_DIR") or "examples/inbox"),
        mock_calendar_file=Path(env("MOCK_CALENDAR_FILE") or "examples/calendar.json"),
        mock_now=env("MOCK_NOW") or "",
        mock_llm_delay=_float(env("MOCK_LLM_DELAY_SECONDS"), 0.0),
        google_credentials_path=Path(env("GOOGLE_CREDENTIALS_PATH") or "secrets/credentials.json"),
        google_token_path=Path(env("GOOGLE_TOKEN_PATH") or "secrets/token.json"),
        label_prefix=env("LABEL_PREFIX") or "Steward",
        digest_hour=_int(env("DIGEST_HOUR"), 18),
    )
