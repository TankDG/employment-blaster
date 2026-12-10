"""Personalised texts for the top contacts, written by the API.

Everything the model sees lives in config/writer.yaml: facts, voice, rules,
one angle per contact group, few-shot examples and the per-contact request.
One call per contact, at most six per company. Needs ANTHROPIC_API_KEY in
.env; without it the pipeline falls back to the template.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import yaml
from .profile import load_config, load_profile, city_names, countries, outreach_language, language_name

from .http import load_env
from .models import Contact, Company, Job

DASHES = {"—": ", ", "–": ", "}


def _no_dashes(s: str) -> str:
    for k, v in DASHES.items():
        s = s.replace(k, v)
    return re.sub(r"[ \t]{2,}", " ", re.sub(r"\s+,", ",", s))


class Writer:
    def __init__(self, config_dir: str | Path = "config"):
        load_env()
        cfg_dir = Path(config_dir)
        self.cfg = load_config(cfg_dir, "writer")
        self.profile = load_profile(cfg_dir)
        self._cities = [c.lower() for c in city_names(self.profile)]
        self._countries = [c.lower() for c in countries(self.profile)]
        self.blocks = yaml.safe_load((cfg_dir / "cv_blocks.yaml").read_text(encoding="utf-8"))
        self.model = self.cfg.get("model", "claude-haiku-5-5")
        self.temperature = float(self.cfg.get("temperature", 0.4))
        self.key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        self._client = None
        self.system = self._assemble_system()

    @property
    def available(self) -> bool:
        return bool(self.key)

    # ------------------------------------------------------------ prompt

    def _assemble_system(self) -> str:
        c = self.cfg
        parts = [
            "You write job-application emails and LinkedIn connection notes on behalf of "
            f"{c.get('candidate_name') or 'the candidate'}. Use only the facts below. Write in the "
            "language the request names. Return JSON only.",
            "# FACTS\n" + c["facts"].strip(),
            "# VOICE\n" + c["voice"].strip(),
            "# RULES\n" + c["rules"].strip(),
            "# ANGLE PER CONTACT GROUP\n" + "\n".join(
                f"[{g}] {t.strip()}" for g, t in (c.get("angles") or {}).items()),
        ]
        ex = c.get("examples") or []
        if ex:
            lines = ["# EXAMPLES (real emails in the right voice; match quality, not wording)"]
            for i, e in enumerate(ex, 1):
                lines.append(f"## Example {i}\nContext: {e['context'].strip()}\n"
                             f"Output: {json.dumps({'subject': e['subject'], 'body': e['body'].strip(), 'linkedin_note': e['linkedin_note']}, ensure_ascii=False)}")
            parts.append("\n".join(lines))
        return "\n\n".join(parts)

    def _cv_items(self, variant: str) -> str:
        plan = self.blocks["experience_variants"].get(variant) or self.blocks["experience_variants"]["base"]
        out = []
        for role in self.blocks["experience"]:
            bullets = role.get("bullets") or {}
            wanted = plan.get(role["id"])
            order = list(bullets) if wanted is None else [b for b in wanted if b in bullets]
            for b in order:
                out.append(" ".join(bullets[b].split()))
            if role.get("one_line") and not order:
                out.append(f"{role.get('title', '')} at {role.get('company', '')} (one line)")
        return " | ".join(out)

    @staticmethod
    def _mentions(contact: Contact, text: str) -> str:
        """Sentences of the posting that name the person, their title or the
        reporting line, so the email can say 'the posting says you...'."""
        if not text:
            return "none"
        sents = re.split(r"(?<=[.!?])\s+|\n+", text)
        keys = [k for k in [contact.last_name, contact.first_name] if k and len(k) > 2]
        tw = [w for w in re.findall(r"[A-Za-z]{3,}", contact.title or "")
              if w.lower() not in {"and", "the", "head", "lead", "senior", "manager", "director", "chief", "officer", "vice", "president"}]
        acr = re.findall(r"\b[A-Z]{2,4}\b", contact.title or "")
        hits = []
        for s in sents:
            sl = s.lower()
            if any(k.lower() in sl for k in keys) or any(a in s for a in acr) \
               or ("report" in sl and any(w.lower() in sl for w in tw)) \
               or ("alignment with" in sl or "closely with" in sl) and any(w.lower() in sl for w in tw):
                hits.append(" ".join(s.split()))
        return " / ".join(hits[:3]) if hits else "none"

    def _group(self, contact: Contact) -> str:
        label = (contact.tier_label or "").split(" (")[0].strip().lower().replace(" ", "_")
        return label if label in (self.cfg.get("angles") or {}) else (label or "unknown")

    def local_office(self, job: Job) -> str:
        """yes when the posting is located in one of the user's cities or
        names an office there; no when it is remote elsewhere or in another
        city; unknown otherwise."""
        loc = (job.location or "").lower()
        desc = (job.description or "").lower()
        city = next((c for c in self._cities if c in loc), "") or next((c for c in self._cities if c in desc), "")
        cc = re.escape(city) if city else "$^"
        office = re.search(rf"{cc}[^.]{{0,40}}\b(office|hq|headquarter|based|team|hub|location)|"
                           rf"\b(office|hq|headquarter|hub)[^.]{{0,40}}{cc}|"
                           rf"\b(startup|company|scale-?up|team)\s+(based\s+)?in\s+{cc}|based in {cc}", desc)
        where = city.title() or "your city"
        # LinkedIn's location field is often just where the job is listed; a
        # remote company says so in the text. That outranks the field.
        remote_co = re.search(r"\b(we work remotely|work remotely|fully remote|100% remote|remote[- ]first|"
                              r"remote company|distributed team|global offsites?|offsites? around the world|no office|anywhere in the world)", desc)
        if "remote" in loc or (remote_co and not office):
            return "no (remote company, no local office: do not mention an office, coffee or meeting in person)"
        if office:
            return f"yes (posting names an office in {where})"
        if any(c in loc for c in self._cities):
            return f"yes (role is located in {where})"
        if loc and not any(k in loc for k in self._countries):
            return f"no (role is in {job.location})"
        return "unknown"

    def build_request(self, contact: Contact, company: Company, job: Job, variant: str = "base") -> str:
        n = int(self.cfg.get("posting_chars", 3000))
        return self.cfg["request"].format(
            berlin_office=self.local_office(job), local_office=self.local_office(job),
            language=language_name(outreach_language(self.profile, location=f"{contact.location or ''} {job.location or ''}")),
            home_city=(self.profile["candidate"].get("home_city") or (self._cities[0].title() if self._cities else "")),
            company=company.name, employees=company.employees or "size unknown",
            sector=company.sector or "sector unknown", website=company.website or company.email_domain or "unknown",
            role=job.title, location=job.location or "location not given", cluster=job.cluster or "none",
            cv_variant=variant, cv_items=self._cv_items(variant),
            posting=" ".join(job.description.split())[:n] or "not available",
            full_name=contact.full_name, title=contact.title or "title unknown",
            group=self._group(contact), contact_location=contact.location or "unknown",
            mentions=self._mentions(contact, job.description),
        )

    # -------------------------------------------------------------- call

    def _call(self, prompt: str) -> dict:
        if self._client is None:
            import anthropic
            self._client = anthropic.Anthropic(api_key=self.key, timeout=90, max_retries=2)
        # The system prompt (facts, rules, examples) is identical for every
        # contact: cached, it is billed at a fraction after the first call.
        system = [{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}]
        kwargs = dict(model=self.model, max_tokens=1200, system=system,
                      messages=[{"role": "user", "content": prompt}])
        # Current models think before answering by default and can spend
        # the whole budget on it; a short email needs no thinking.
        attempts = [dict(kwargs, thinking={"type": "disabled"}, temperature=self.temperature),
                    dict(kwargs, thinking={"type": "disabled"}),
                    dict(kwargs, temperature=self.temperature),
                    dict(kwargs)]
        last = None
        for kw in attempts:
            try:
                msg = self._client.messages.create(**kw)
                break
            except TypeError as exc:
                last = exc
                continue
            except Exception as exc:  # noqa: BLE001
                # an API-side rejection of a parameter: try the next shape
                if "thinking" in str(exc) or "temperature" in str(exc):
                    last = exc
                    continue
                raise
        else:
            raise RuntimeError(f"no accepted request shape: {last}")
        text = "".join(getattr(b, "text", "") or "" for b in msg.content)
        self.last_raw = text
        self.last_stop = getattr(msg, "stop_reason", "")
        # strip a ```json fence if the model added one
        text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip())
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise ValueError(f"no JSON in the answer (stop={self.last_stop}, {len(text)} chars): {text[:160]!r}")
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError as exc:
            raise ValueError(f"bad JSON (stop={self.last_stop}): {exc}; starts {m.group(0)[:120]!r}")

    def write(self, contact: Contact, company: Company, job: Job, variant: str = "base") -> dict:
        out = self._call(self.build_request(contact, company, job, variant))
        for k in ("subject", "body", "linkedin_note"):
            if isinstance(out.get(k), str):
                out[k] = _no_dashes(out[k]).strip()
        note = out.get("linkedin_note") or ""
        if len(note) > 200:
            cut = note[:200]
            note = cut[:cut.rfind(" ")].rstrip(",;:") + "."
        out["linkedin_note"] = note
        return out
