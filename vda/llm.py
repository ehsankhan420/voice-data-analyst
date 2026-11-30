"""Thin LLM adapter. The rest of the code only calls `llm.json(system, user, schema)`.

Two providers, picked in .env:
  * gemini    - Google Gemini free tier (default)
  * anthropic - Claude (Haiku 5.5 by default)
Responses are cached on disk by prompt hash, so re-running the evaluation
does not spend free-tier quota twice.
"""
import hashlib
import json
import time

from .config import CACHE_DIR, SETTINGS


STICKY_S = 600  # keep using the model that last worked for 10 minutes
RETRYABLE = ("429", "RESOURCE_EXHAUSTED", "503", "UNAVAILABLE", "500", "504", "DEADLINE", "overloaded",
             "timed out", "timeout", "getaddrinfo", "ConnectError", "Connection", "connection", "ReadError",
             "RemoteProtocolError", "disconnected", "502", "reset by peer")


class LLMError(RuntimeError):
    pass


class LLM:
    def __init__(self, provider: str | None = None, use_cache: bool = True):
        self.provider = (provider or SETTINGS.llm_provider).lower()
        self.use_cache = use_cache
        self.cache_dir = CACHE_DIR / "llm"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._client = None
        self.last_model, self.last_ok = None, 0.0
        if self.provider == "gemini":
            self.model = SETTINGS.gemini_model
            self.fallbacks = [m.strip() for m in SETTINGS.gemini_fallbacks.split(",") if m.strip()]
        elif self.provider == "anthropic":
            self.model = SETTINGS.anthropic_model
            self.fallbacks = []
        else:
            raise LLMError(f"Unknown LLM_PROVIDER '{self.provider}' (use gemini or anthropic)")

    @property
    def name(self) -> str:
        return f"{self.provider}:{self.model}"

    # ------------------------------------------------------------------ public
    def json(self, system: str, user: str, schema: dict) -> dict:
        """Return a dict that follows `schema` (a JSON-schema object)."""
        key = hashlib.sha256(json.dumps([self.name, system, user, schema]).encode()).hexdigest()
        path = self.cache_dir / f"{key}.json"
        if self.use_cache and path.exists():
            return json.loads(path.read_text(encoding="utf-8"))

        text = self._call_with_retry(system, user, schema)
        try:
            data = json.loads(_strip_fences(text))
        except json.JSONDecodeError as e:
            raise LLMError(f"LLM did not return valid JSON: {text[:300]}") from e
        if self.use_cache:
            path.write_text(json.dumps(data), encoding="utf-8")
        return data

    # ----------------------------------------------------------------- private
    def _call_with_retry(self, system, user, schema, rounds: int = 2) -> str:
        """Free tiers are often busy. A model that answers 'overloaded' / 'rate limited' is
        skipped at once and the next model in the fallback list is tried. The model that worked
        last is tried first next time (for STICKY_S seconds), so later questions stay fast."""
        chain = [self.model] + [m for m in self.fallbacks if m != self.model]
        if self.last_model and time.time() - self.last_ok < STICKY_S:
            chain.remove(self.last_model)
            chain.insert(0, self.last_model)
        last = None
        for r in range(rounds):
            for model in chain:
                try:
                    if self.provider == "gemini":
                        text = self._gemini(system, user, schema, model)
                    else:
                        text = self._anthropic(system, user, schema, model)
                    self.last_model, self.last_ok = model, time.time()
                    return text
                except LLMError:
                    raise
                except Exception as e:  # rate limits / overload / network
                    last = e
                    if not any(s in str(e) for s in RETRYABLE):
                        raise LLMError(f"{self.provider}:{model} call failed: {str(e)[:300]}") from e
            if r < rounds - 1:
                time.sleep(3)
        raise LLMError(f"All models are busy right now ({', '.join(chain)}). Please try again in a minute. "
                       f"Last error: {str(last)[:150]}")

    def _gemini(self, system, user, schema, model) -> str:
        from google import genai
        from google.genai import types

        if not SETTINGS.gemini_api_key:
            raise LLMError("GEMINI_API_KEY is not set in .env")
        if self._client is None:
            self._client = genai.Client(api_key=SETTINGS.gemini_api_key,
                                        http_options=types.HttpOptions(timeout=12_000))
        resp = self._client.models.generate_content(
            model=model,
            contents=user,
            config=types.GenerateContentConfig(
                system_instruction=system,
                response_mime_type="application/json",
                response_json_schema=schema,
                temperature=0,
                # Thinking makes answers slower (measured 7.6 s -> 1.1 s on flash-lite). The hard
                # parts (dates, numbers, safety) are done in code, so little thinking is needed.
                thinking_config=types.ThinkingConfig(thinking_level="MINIMAL" if "lite" in model else "LOW"),
            ),
        )
        if not resp.text:
            raise LLMError("Gemini returned an empty response")
        return resp.text

    def _anthropic(self, system, user, schema, model) -> str:
        import anthropic

        if self._client is None:
            self._client = anthropic.Anthropic(api_key=SETTINGS.anthropic_api_key or None, timeout=12.0)
        resp = self._client.messages.create(
            model=model,
            max_tokens=4000,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        )
        if resp.stop_reason == "refusal":
            raise LLMError("The model declined this request")
        return next(b.text for b in resp.content if b.type == "text")


def _strip_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t
        t = t.rsplit("```", 1)[0]
    return t.strip()
