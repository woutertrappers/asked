"""Find or mask secrets and personal data before anything is written. Never prints a value.

Two levels:
  credentials  built-in patterns + gitleaks when installed. Masked in the log ([REDACTED:<rule>]).
  personal     IBAN, Belgian national number, phone, e-mail outside the allowed domains
               ([guard] allowed_email_domains). Block a canon item or a generated line; the log
               keeps them (too much noise to mask).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess

# A value that only points at a secret ($VAR, <placeholder>, os.environ, ...) is not one.
_NOT_PLACEHOLDER = r"(?!\$|<|\{|\*{3}|x{4}|\[REDACTED|os\.|process\.env|env\.)"
# Key names, without a word boundary in front: DB_PASSWORD, dbPassword, PGPASSWORD, AWS_SECRET_ACCESS_KEY.
_SECRET_KEY = (r"(?:password|passwd|(?<!old)pwd|passphrase|wachtwoord|passwort|mot_?de_?passe|client[_-]?secret"
               r"|secret(?:[_-]?access)?(?:[_-]?key)?(?:[_-]?base)?|api[_-]?key|access[_-]?key|private[_-]?key|token)")

CREDENTIAL_RULES = [
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)")),
    ("age-secret-key", re.compile(r"AGE-SECRET-KEY-1[0-9A-Z]{58}")),
    ("anthropic-key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("openai-key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{32,}")),
    ("stripe-key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{20,}")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("gitlab-token", re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}")),
    ("npm-token", re.compile(r"\bnpm_[A-Za-z0-9]{36}")),
    ("pypi-token", re.compile(r"\bpypi-[A-Za-z0-9_\-]{50,}")),
    ("huggingface-token", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
    ("sendgrid-key", re.compile(r"\bSG\.[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{20,}")),
    ("slack-token", re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}")),
    ("slack-webhook", re.compile(r"hooks\.slack\.com/services/([A-Za-z0-9/]{30,})")),
    ("aws-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
    # Authorization: Bearer ..., and a bare "Bearer <token>" (a token has a digit; prose does not)
    ("auth-header", re.compile(r"(?i)\bauthorization[\"']?[ \t]*[:=][ \t]*[\"']?(?:bearer|basic|token|apikey)[ \t]+"
                               + _NOT_PLACEHOLDER + r"([A-Za-z0-9._~+/=\-]{8,})")),
    ("bearer-token", re.compile(r"(?i)\bbearer[ \t]+(?=[A-Za-z._~+/=\-]*\d)([A-Za-z0-9._~+/=\-]{16,})")),
    # user:password@host in a URL or connection string; the user may be empty (redis://:pw@host),
    # the password may contain "@"
    ("url-password", re.compile(r"(?<=://)[^/\s:@]*:(?!\[?REDACTED|\$|<|\{)([^\s/\"'`]{6,})(?=@)")),
    ("cli-secret", re.compile(
        r"(?i)--(?:password|passwd|token|secret|api[_-]?key|client[_-]?secret|access[_-]?token)(?:[ \t]+|=)"
        r"[\"']?(?!-)" + _NOT_PLACEHOLDER + r"([^\s\"'`]{6,})")),
    ("basic-auth-flag", re.compile(r"(?<!\S)(?:-u|--user)[ \t]+[\"']?[^\s:\"']+:" + _NOT_PLACEHOLDER
                                   + r"([^\s\"']{6,})")),
    # password=..., "token": "...", SECRET_KEY => '...' (also JSON-escaped quotes)
    ("assigned-secret", re.compile(
        r"(?i)" + _SECRET_KEY + r"(?:\\?[\"'])?[ \t]*(?:=>|:=|[:=])[ \t]*(?:"
        r"\\?\"" + _NOT_PLACEHOLDER + r"((?:[^\"\\\n]|\\[^\"\n]){6,})\\?\""
        r"|'" + _NOT_PLACEHOLDER + r"([^'\n]{6,})'"
        r"|" + _NOT_PLACEHOLDER + r"([^\s\"'`]{8,}))")),
]

PERSONAL_RULES = [
    ("iban", re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){2,7}(?:\s?[A-Z0-9]{1,3})?\b")),
    ("be-national-number", re.compile(r"\b\d{2}\.?\d{2}\.?\d{2}[-.]?\d{3}\.?\d{2}\b")),
    ("phone", re.compile(r"(?<![\w+])\+\d{2}[\s.]?\(?\d{1,4}\)?(?:[\s.]?\d{2,4}){2,4}\b")),
    ("email", re.compile(r"\b[A-Za-z0-9._%+\-]+@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})\b")),
]


def _iban_ok(s: str) -> bool:
    s = s.replace(" ", "")
    if not 15 <= len(s) <= 34:
        return False
    return int("".join(str(int(c, 36)) for c in s[4:] + s[:4])) % 97 == 1


def _national_number_ok(s: str) -> bool:
    d = re.sub(r"\D", "", s)
    if len(d) != 11:
        return False
    base, check = int(d[:9]), int(d[9:])
    return 97 - base % 97 == check or 97 - int("2" + d[:9]) % 97 == check


def _gitleaks(text: str) -> list[tuple[str, str]]:
    exe = shutil.which("gitleaks")
    if not exe:
        return []
    try:
        r = subprocess.run([exe, "stdin", "--no-banner", "--report-format", "json", "--report-path", "-"],
                           input=text, capture_output=True, text=True, timeout=20)
        return [(f"gitleaks:{f['RuleID']}", f["Secret"]) for f in json.loads(r.stdout or "[]") if f.get("Secret")]
    except Exception:  # noqa: BLE001  gitleaks broken: fall back on the built-in rules
        return []


def _builtin(text: str) -> list[tuple[str, str]]:
    hits = []
    for rule, rx in CREDENTIAL_RULES:
        for m in rx.finditer(text):
            val = next((v for v in m.groups() if v), m.group(0))
            hits.append((rule, val.rstrip(",;.)") if rule == "assigned-secret" else val))
    return hits


def credentials(text: str, gitleaks: bool = True) -> list[tuple[str, str]]:
    """(rule, value) for every credential in the text."""
    hits = _builtin(text) + (_gitleaks(text) if gitleaks else [])
    seen, out = set(), []
    for rule, val in hits:
        if len(val) >= 6 and val not in seen:
            seen.add(val)
            out.append((rule, val))
    return out


def personal(text: str, allowed_domains: tuple[str, ...] = ("example.com",)) -> list[tuple[str, str]]:
    hits = []
    for rule, rx in PERSONAL_RULES:
        for m in rx.finditer(text):
            val = m.group(0)
            if rule == "iban" and not _iban_ok(val):
                continue
            if rule == "be-national-number" and not _national_number_ok(val):
                continue
            domain = m.group(1).lower() if rule == "email" else ""
            if domain and any(domain == d.lower() or domain.endswith("." + d.lower()) for d in allowed_domains):
                continue
            hits.append((rule, val))
    return hits


def redact_document(text: str, known: list[tuple[str, str]] | None = None) -> tuple[str, list[str]]:
    """redact() per section ("## " and "=== " headings), so an unterminated private key block takes
    its own section with it and not the rest of the document. gitleaks scans once."""
    if known is None:
        known = _gitleaks(text)
    out, rules = [], []
    for part in re.split(r"(?m)^(?=## |=== )", text):
        clean, found = redact(part, known=known)
        out.append(clean)
        rules += found
    return "".join(out), rules


def redact(text: str, known: list[tuple[str, str]] | None = None) -> tuple[str, list[str]]:
    """Replace credentials by [REDACTED:<rule>]. -> (new text, rules that hit).
    `known`: findings of an earlier scan over a larger text (gitleaks once per file on import)
    are used instead of scanning this text again; the built-in rules still run."""
    rules = []
    found = credentials(text) if known is None else [h for h in credentials(text, gitleaks=False) + known
                                                     if h[1] in text]
    for rule, val in sorted(found, key=lambda h: -len(h[1])):   # longest first
        if val in text:
            text = text.replace(val, f"[REDACTED:{rule}]")
            rules.append(rule)
    return text, rules


def blocked(text: str, allowed_domains: tuple[str, ...] = ("example.com",)) -> list[str]:
    """Rule names that stop a canon item or generated line. Never the values."""
    return sorted({r for r, _ in credentials(text) + personal(text, allowed_domains)})
