"""The AI service, set on the page under Settings › AI service: Service, Address, Model, API key, System
prompt prefix and one "Check Connection & Save".

- Services: OpenAI-compatible (a local MLX or Ollama server, or OpenAI), Anthropic, Gemini, or AI features
  off (Steward's built-in rules).
- "Check Connection & Save" saves what is in the form, then sends one tiny request to the service. On
  success the page is offered the service's model list.
- The settings live in `.steward/ai.json`. The key is stored encrypted (secret_box.py) and only ever shown
  back as eight dots and its last four characters. That masked value sent back unchanged keeps the saved
  key; an empty value clears it.
- A saved key belongs to the service and the address it was saved for. It is never sent anywhere else:
  after the service or the address's host or port changes, the key has to be pasted again.
- Until a service is saved here, the environment decides exactly as before (`STEWARD_LLM`, `STEWARD_MODEL`,
  `GEMINI_API_KEY`, `ANTHROPIC_API_KEY` in `~/.hermes/.env` or the shell). A saved service wins over it. A saved
  Gemini or Anthropic service with no key of its own uses the environment's key, and that key only ever
  goes to the service's own fixed address.
- A saved service that cannot be used (no key, a key that cannot be read) says why, on the page, on stderr
  and in each run's trace; the built-in rules read the mail meanwhile.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import urllib.error
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import egress, providers
from .config import DEFAULT_GEMINI_MODEL, DEFAULT_MODEL
from .redact import redact

if TYPE_CHECKING:
    import anthropic

    from .config import Settings
    from .llm import Classifier
    from .models import Classification, Email
    from .secret_box import SecretBox
    from .signals import Signals

PROVIDERS = ("openai", "anthropic", "gemini", "mock")
NAMES = {"openai": "OpenAI-compatible", "anthropic": "Anthropic", "gemini": "Gemini", "mock": "Built-in rules"}
ENV_KEYS = {"gemini": "GEMINI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
DEFAULT_AI = {"provider": "mock", "base_url": "", "model": "", "api_key": "", "system_prefix": ""}
SUGGESTED = {  # what the form fills in when a service is picked and the fields still hold another service's values
    "openai": {"base_url": "http://127.0.0.1:8089/v1", "model": "default_model"},
    "anthropic": {"base_url": providers.ANTHROPIC_URL, "model": DEFAULT_MODEL},
    "gemini": {"base_url": "", "model": DEFAULT_GEMINI_MODEL},
    "mock": {"base_url": "", "model": ""},
}
MASK = "•" * 8
LIMITS = {"base_url": 300, "model": 120, "api_key": 400, "system_prefix": 200}
MODEL_CHARS = re.compile(r"^[A-Za-z0-9._:/@+-]{1,120}$")
# A key that plainly belongs to another service is never sent to this one.
FOREIGN_KEYS = {"gemini": ("sk-",), "anthropic": ("AIza", "AQ.")}

CHECK_SYSTEM = 'This is a connection check. Return only the JSON object {"ok":true}.'
CHECK_USER = 'Return {"ok":true}.'
CHECK_OK = re.compile(r'"ok"\s*:\s*true')
OFF = "AI is turned off. Choose an AI service in Settings."
RULES_MEANWHILE = " The built-in rules read the mail until then."


def mask(key: str) -> str:
    """A saved key as the page may show it: eight dots and its last four characters; a short key, dots only."""
    return "" if not key else MASK + (key[-4:] if len(key) >= 12 else "")


def service_endpoint(provider: str, base_url: str) -> str:
    """"host:port" the service is called at: what a saved key is tied to."""
    if provider == "openai":
        return providers.endpoint(base_url)
    if provider == "anthropic":
        return providers.endpoint(providers.anthropic_base(base_url))
    return f"{providers.GEMINI_HOST}:443" if provider == "gemini" else ""


class AIService:
    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir)
        self.path = self.dir / "ai.json"

    @property
    def box(self) -> SecretBox:
        from .secret_box import SecretBox  # imported here: only a saved key needs the cryptography package

        return SecretBox(self.dir)

    # ---- reading

    def _load(self) -> tuple[dict, dict]:
        """(the stored values with the key opened, what is known about them). Never sent to the page."""
        values = dict(DEFAULT_AI)
        meta = {"saved": False, "corrupt": False, "key_unreadable": False, "key_provider": "", "key_endpoint": ""}
        if not self.path.exists():
            return values, meta
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(stored, dict) or stored.get("provider") not in PROVIDERS:
                raise ValueError("not a saved service")
            if any(not isinstance(stored.get(k, ""), str) for k in (*DEFAULT_AI, "key_provider", "key_endpoint")):
                raise ValueError("not text")
        except (OSError, ValueError):
            meta["corrupt"] = True
            return values, meta
        meta["saved"] = True
        values.update({k: stored[k] for k in DEFAULT_AI if k in stored})
        meta["key_provider"], meta["key_endpoint"] = stored.get("key_provider", ""), stored.get("key_endpoint", "")
        if values["api_key"]:
            from .secret_box import SecretKeyError

            try:
                values["api_key"] = self.box.open(values["api_key"])
            except SecretKeyError:  # no secret.key, not a key, or sealed with another one: there is no usable key
                values["api_key"] = ""
                meta["key_unreadable"] = True
        return values, meta

    def saved(self) -> bool:
        return self._load()[1]["saved"]

    def settings(self) -> dict:
        return self._load()[0]

    @staticmethod
    def _key(values: dict, meta: dict) -> str:
        """The key a call to the saved service uses. The saved key, only for the service and address it was
        saved for. Otherwise the environment's key, only for Gemini and for Anthropic at its own address."""
        provider = values["provider"]
        here = service_endpoint(provider, values["base_url"])
        if values["api_key"] and (meta["key_provider"], meta["key_endpoint"]) == (provider, here):
            return values["api_key"]
        if provider == "gemini" or (provider == "anthropic" and providers.anthropic_base(values["base_url"]) == providers.ANTHROPIC_URL):
            return os.environ.get(ENV_KEYS[provider], "")
        return ""

    def state(self) -> dict:
        """The saved service as a run may use it: values, the key to use, whether it can be used and, if
        not, why (in words for the owner)."""
        values, meta = self._load()
        provider, name = values["provider"], NAMES[values["provider"]]
        out = {"values": values, "saved": meta["saved"], "key": "", "usable": False, "problem": "", "env_key": False}
        if meta["corrupt"]:
            out["problem"] = (f"The saved AI service file ({self.path.name} in the state folder) cannot be read, so the "
                              "environment decides. Save the service again under Settings › AI service.")
            return out
        if not meta["saved"] or provider == "mock":
            return out
        key = out["key"] = self._key(values, meta)
        out["env_key"] = bool(key) and key != values["api_key"]
        address = providers.address_problem(values["base_url"]) if provider == "openai" else ""
        if address:
            out["problem"] = f"The AI service saved on the page ({name}) has no usable address: {address}"
        elif meta["key_unreadable"] and not key:
            out["problem"] = f"The AI service saved on the page ({name}): the saved key cannot be read; paste it again."
        elif provider in ENV_KEYS and not key:
            out["problem"] = f"The AI service saved on the page ({name}) has no API key; paste one and save."
        else:
            out["usable"] = True
        if out["problem"]:
            out["problem"] += RULES_MEANWHILE
        return out

    def public_settings(self, live: Settings | None = None) -> dict:
        """What the page gets: the key only masked. Before anything is saved here, the service and model
        shown are the ones the environment chose (`live`)."""
        state = self.state()
        values, saved = dict(state["values"]), state["saved"]
        if not saved and live is not None:
            values["provider"] = live.llm if live.uses_model and live.llm in PROVIDERS else "mock"
            values["model"] = live.model if values["provider"] != "mock" else ""
        provider = values["provider"]
        env_key = state["env_key"] if saved else bool(os.environ.get(ENV_KEYS.get(provider, ""), ""))
        key_set = (provider == "mock" or state["usable"]) if saved else (provider not in ENV_KEYS or env_key)
        values["api_key"] = mask(values["api_key"])
        return {**values, "name": NAMES[provider], "saved": saved, "env_key": env_key, "key_set": key_set,
                "problem": state["problem"], "suggested": SUGGESTED}

    # ---- saving

    @contextlib.contextmanager
    def _lock(self):
        """One save at a time, across processes (the page's server and a command line share the folder)."""
        self.dir.mkdir(parents=True, exist_ok=True)
        lock = self.dir / "ai.lock"
        handle = os.fdopen(os.open(lock, os.O_RDWR | os.O_CREAT, 0o600), "a+")  # closed below
        with contextlib.suppress(OSError):
            os.chmod(lock, 0o600)
        try:
            try:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            except ImportError:  # no fcntl on this system: the unique temporary file still keeps each write whole
                pass
            yield
        finally:
            handle.close()

    def update_settings(self, changes: dict) -> None:
        """Save the form. Raises ValueError with the reason, and then nothing has changed."""
        from .secret_box import SecretKeyError

        try:
            with self._lock():
                self._update(changes if isinstance(changes, dict) else {})
        except (OSError, SecretKeyError) as exc:
            raise ValueError(f"Could not write {self.path.name} ({type(exc).__name__}); nothing changed.") from None

    def _update(self, changes: dict) -> None:
        values, meta = self._load()
        old_key, kept = values["api_key"], True
        for key, value in changes.items():
            if key not in DEFAULT_AI:
                continue
            if not isinstance(value, str) or len(value) > LIMITS.get(key, 40):
                raise ValueError(f"{key} is not a short text value.")
            if key == "api_key":
                if old_key and value == mask(old_key):
                    continue  # the masked value sent back unchanged: keep the saved key
                if value.startswith("•"):
                    raise ValueError("Clear the field, then paste the whole new key.")
                kept = False
            values[key] = value if key == "system_prefix" else value.strip()
        provider = values["provider"]
        if provider not in PROVIDERS:
            raise ValueError("Choose a service: OpenAI-compatible, Anthropic, Gemini or AI features off.")
        if provider != "mock":
            values["model"] = values["model"] or SUGGESTED[provider]["model"]
            if not MODEL_CHARS.match(values["model"]):
                raise ValueError("That is not a model name.")
        if values["base_url"] or provider == "openai":  # checked for every service, also one that does not use it
            problem = providers.address_problem(values["base_url"]) if values["base_url"] else "Enter the service's address."
            if not problem and provider == "anthropic" and not providers.is_anthropic(values["base_url"]):
                problem = "For Anthropic, leave the address empty or use one at anthropic.com."
            if problem:
                raise ValueError(problem)
        key = values["api_key"]
        if key and (any(c.isspace() or not c.isprintable() for c in key) or not key.isascii()):
            raise ValueError("That is not an API key.")
        if key and not kept and FOREIGN_KEYS.get(provider) and key.startswith(FOREIGN_KEYS[provider]):
            raise ValueError(f"That key belongs to another service, not {NAMES[provider]}; it was not saved or sent.")
        if any(ord(c) < 32 and c not in "\n\t" for c in values["system_prefix"]):
            raise ValueError("The system prompt prefix holds a character that cannot be sent.")
        # The key stays tied to the service and address it was saved for. AI features off keeps it, unused.
        here = service_endpoint(provider, values["base_url"])
        tied = (meta["key_provider"], meta["key_endpoint"])
        if not key:
            tied = ("", "")
        elif not kept:
            tied = (provider, here)
        elif provider != "mock" and tied != (provider, here):
            raise ValueError("Paste the key for this service again.")
        stored = {**values, "api_key": self.box.seal(key) if key else "", "key_provider": tied[0], "key_endpoint": tied[1]}
        fd, tmp = tempfile.mkstemp(prefix="ai.", suffix=".tmp", dir=self.dir)  # mode 600, a name of its own
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(json.dumps(stored, ensure_ascii=False, indent=1) + "\n")
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    # ---- using

    def apply(self, settings: Settings) -> None:
        """Make these running settings use the saved service. With nothing saved (or a file that cannot be
        read) they are left alone: the environment decides, as before. A saved service that cannot work yet
        leaves the built-in rules reading the mail, and `settings.service_problem` says why."""
        state = self.state()
        s, provider = state["values"], state["values"]["provider"]
        settings.service_problem = state["problem"]
        # The saved address is the one host more this service needs. The one added for the service before is
        # taken off these settings now, so the next run no longer allows it (a run in progress keeps its list).
        extra = [h for h in settings.egress_extra_hosts if h != settings.service_host_added]
        settings.service_host_added = ""
        if state["saved"]:
            settings.service_saved = True
            settings.llm = provider if state["usable"] else "mock"
            settings.base_url, settings.system_prefix = s["base_url"], s["system_prefix"]
            settings.service_host = service_endpoint(provider, s["base_url"]) if state["usable"] else ""
            if provider != "mock":
                settings.model = s["model"] or SUGGESTED[provider]["model"]
            if provider == "gemini":
                settings.gemini_api_key_set = bool(state["key"])
            if provider == "anthropic":
                settings.anthropic_api_key_set = bool(state["key"])
            host = settings.service_host.rsplit(":", 1)[0] if provider in ("openai", "anthropic") else ""
            if state["usable"] and host and host not in extra:
                extra.append(host)
                settings.service_host_added = host
        elif settings.service_saved:  # the file these running settings came from is gone or unreadable
            settings.service_saved, settings.llm, settings.service_host = False, "mock", ""
            settings.service_problem = settings.service_problem or (
                "The AI service saved on the page is gone; the built-in rules read the mail until Steward is restarted.")
        settings.egress_extra_hosts = extra
        egress.allow_also(extra)  # the host saved before leaves the live list when the next run installs its own

    def list_models(self) -> dict:
        """The saved service's model ids. A service that cannot be used is not asked at all."""
        state = self.state()
        s = state["values"]
        if not state["usable"]:
            return {"models": [], **({"error": state["problem"]} if state["problem"] else {})}
        try:
            with egress.quiet():  # a refused host here is an answer for the page, never a reason to stop the agent
                return {"models": providers.list_models(s["provider"], base_url=s["base_url"], api_key=state["key"])}
        except Exception as error:  # noqa: BLE001 - the page shows the reason
            return {"models": [], "error": _plain(error, state["key"])}

    def check_connection(self, settings: Settings, ask: Callable[[Settings, dict, str], str] | None = None) -> dict:
        """"Check Connection & Save": one tiny request to the saved service. It passes when the reply holds
        "ok": true."""
        state = self.state()
        s, key = state["values"], state["key"]
        if state["saved"] and s["provider"] == "mock" or not state["saved"] and not state["problem"]:
            return {"ok": False, "off": True, "error": OFF}
        if not state["usable"]:
            return {"ok": False, "error": state["problem"]}
        try:
            with egress.quiet():
                reply = str((ask or self._ask)(settings, s, key))
            if not CHECK_OK.search(reply):
                return {"ok": False, "error": f"Unexpected reply from the AI: {_clean(reply[:80], key)}"}
            return {"ok": True, "reply": _clean(reply[:40], key)}
        except Exception as error:  # noqa: BLE001 - the page shows the reason
            return {"ok": False, "error": _plain(error, key)}

    @staticmethod
    def _ask(settings, s: dict, key: str) -> str:
        """The connection check's one request, built the way that service's classifier builds its own."""
        from . import llm

        provider, model = s["provider"], s["model"] or SUGGESTED[s["provider"]]["model"]
        if provider == "openai":
            data = providers.OpenAITransport(s["base_url"], key, timeout=30.0, retries=0).post(
                {"model": model, "max_tokens": 1000,
                 "messages": [{"role": "system", "content": providers.with_prefix(s["system_prefix"], CHECK_SYSTEM)},
                              {"role": "user", "content": CHECK_USER}]})
            return providers.THINKING.sub("", providers.answer_text(data)[0])
        if provider == "gemini":
            config: dict[str, Any] = {"maxOutputTokens": 1000, "temperature": 1.0}
            if settings.gemini_thinking:
                config["thinkingConfig"] = {"thinkingLevel": settings.gemini_thinking}
            data = llm.GeminiTransport(key, timeout=30.0, retries=0).post(model, {
                "systemInstruction": {"parts": [{"text": CHECK_SYSTEM}]},
                "contents": [{"role": "user", "parts": [{"text": CHECK_USER}]}], "generationConfig": config})
            candidates = data.get("candidates") or []
            parts = (candidates[0].get("content") or {}).get("parts", []) if candidates else []
            return "".join(part.get("text", "") for part in parts if not part.get("thought"))
        client = anthropic_client(key, s["base_url"]).with_options(max_retries=0, timeout=30.0)
        response = client.messages.create(model=model, max_tokens=400, system=CHECK_SYSTEM,
                                          messages=[{"role": "user", "content": CHECK_USER}])
        return "".join(getattr(block, "text", "") for block in response.content or [])


def anthropic_client(key: str, address: str = "") -> anthropic.Anthropic:
    """An Anthropic client for a saved service: the key given, Anthropic's own address unless the saved one
    is at anthropic.com, and no redirect followed (it would carry the key header to another host)."""
    import anthropic

    return anthropic.Anthropic(api_key=key, base_url=providers.anthropic_base(address), max_retries=2, timeout=60.0,
                               http_client=anthropic.DefaultHttpxClient(follow_redirects=False))


def saved_classifier(settings: Settings) -> Classifier:
    """The classifier for the service saved on the page (`make_classifier` calls this when one is saved)."""
    from . import llm

    state = AIService(settings.state_dir).state()
    s, key, provider = state["values"], state["key"], state["values"]["provider"]
    if not state["usable"] or provider != settings.llm:
        raise llm.ClassifierError(_clean(state["problem"], key) or f"the saved AI service is {provider}, not {settings.llm}")
    if provider == "openai":
        return providers.OpenAICompatibleClassifier(settings, s["base_url"], key, s["system_prefix"])
    if provider == "gemini":
        return llm.GeminiClassifier(settings, transport=llm.GeminiTransport(key))

    class SavedAnthropicClassifier(llm.AnthropicClassifier):
        """The Anthropic classifier with the saved key: any error text has the key taken out before it can
        reach the trace."""

        def classify(self, mail: Email, sig: Signals) -> tuple[Classification, dict]:
            try:
                return super().classify(mail, sig)
            except llm.ClassifierError as exc:
                raise llm.ClassifierError(_clean(str(exc), key)[:300]) from None

    return SavedAnthropicClassifier(settings, client=anthropic_client(key, s["base_url"]))


def load(settings: Settings) -> None:
    """Apply the service saved in this state folder, if any, to settings just read from the environment."""
    AIService(settings.state_dir).apply(settings)


def _clean(text: str, key: str) -> str:
    text = redact(text or "")
    return text.replace(key, "[SECRET]") if key else text


def _plain(error: Exception, key: str) -> str:
    """The reason in words, never with the key in it."""
    status = getattr(error, "status_code", None)  # an Anthropic client error
    text = str(error)
    api = re.match(r"API error (\d{3}):?\s*(.*)", text, re.DOTALL)  # a ClassifierError from a transport
    if isinstance(error, egress.EgressBlocked):
        return "that address is not one Steward may reach"
    if isinstance(error, urllib.error.HTTPError):
        status, detail = error.code, ""
    elif api:
        status, detail = int(api.group(1)), api.group(2)
    elif isinstance(status, int):
        detail = str(getattr(error, "message", "") or "")
    elif isinstance(error, urllib.error.URLError):
        return f"could not reach the service ({type(error.reason).__name__})"
    elif text.startswith("network error") or type(error).__name__ in ("APIConnectionError", "APITimeoutError"):
        return "could not reach the service" + (f" ({text.split(': ', 1)[1][:60]})" if text.startswith("network error: ") else "")
    else:
        return _clean(text, key)[:300] or type(error).__name__
    if 300 <= status < 400:
        return f"the service answered with a redirect (HTTP {status}), which Steward does not follow"
    if status in (401, 403):
        return f"the service refused the key (HTTP {status})"
    detail = " ".join(_clean(detail, key).split())[:160]
    return f"the service answered HTTP {status}" + (f": {detail}" if detail else "")
