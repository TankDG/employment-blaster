"""Gmail from the app, with an app password.

Reading and drafts go over IMAP (imap.gmail.com), sending over SMTP
(smtp.gmail.com). What it does:
  * sends the emails the person ticked in the app and confirmed (text,
    signature with picture, CV attached); the daily limit is enforced by
    the caller
  * or creates them as drafts in the user's Drafts instead
  * files everything under the label "Jobs/<Company>"
  * sees which emails were sent, who replied and which addresses bounced
  * spots mail that looks like a rejection, for the user to confirm
  * moves a rejected company's mail to "Jobs Rejected/<Company>"

Needs GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env (a 16-character app
password from myaccount.google.com/apppasswords; 2-Step Verification must
be on).
"""

from __future__ import annotations

import base64
import html
import imaplib
import os
import re
import time
from datetime import date
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

from .http import load_env

LABEL_ROOT = "Jobs"
LABEL_REJECTED = "Jobs Rejected"

REJECTION_WORDS = [
    "unfortunately", "not be moving forward", "not moving forward", "other candidates",
    "decided not to proceed", "not to move forward", "regret to inform", "won't be moving",
    "leider", "absage", "anderen kandidaten",                       # German
    "lamentablemente", "otros candidatos", "no continuar",           # Spanish
    "malheureusement", "d'autres candidats",                         # French
    "purtroppo", "altri candidati",                                  # Italian
    "infelizmente", "outros candidatos",                             # Portuguese
    "helaas", "andere kandidaten",                                   # Dutch
]
REJECTION_RX = re.compile("|".join(re.escape(w) for w in REJECTION_WORDS), re.I)


def mutf7(s: str) -> str:
    """IMAP modified UTF-7, the encoding of folder (label) names."""
    out, buf = [], []

    def flush():
        if buf:
            b = "".join(buf).encode("utf-16-be")
            out.append("&" + base64.b64encode(b).decode("ascii").rstrip("=").replace("/", ",") + "-")
            buf.clear()

    for ch in s:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def _q(name: str) -> str:
    return '"' + mutf7(name).replace("\\", "\\\\").replace('"', '\\"') + '"'


def label_name(company: str, rejected: bool = False) -> str:
    clean = re.sub(r"[/\\\"]+", "-", (company or "Other")).strip() or "Other"
    return f"{LABEL_REJECTED if rejected else LABEL_ROOT}/{clean}"


def body_html(text: str, signature_html: str) -> str:
    paras = [p for p in re.split(r"\n\s*\n", (text or "").strip()) if p.strip()]
    inner = "".join(f"<p style=\"margin:0 0 12px\">{html.escape(p).replace(chr(10), '<br>')}</p>" for p in paras)
    return f'<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#222;line-height:1.5">{inner}{signature_html}</div>'


class Gmail:
    def __init__(self, imap_factory=None):
        load_env()
        self.address = os.environ.get("GMAIL_ADDRESS", "").strip()
        self.password = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
        self._factory = imap_factory or (lambda: imaplib.IMAP4_SSL("imap.gmail.com", 993))
        self.imap = None
        self.folders: dict[str, str] = {}      # drafts / sent / all -> raw (already encoded) folder name
        self._labels: set[str] = set()

    @property
    def available(self) -> bool:
        return bool(self.address and self.password)

    # ----------------------------------------------------------- session

    def connect(self) -> "Gmail":
        if not self.available:
            raise RuntimeError("Gmail is not set up: add GMAIL_ADDRESS and GMAIL_APP_PASSWORD in Setup > Keys")
        self.imap = self._factory()
        try:
            self.imap.login(self.address, self.password)
        except imaplib.IMAP4.error as exc:
            raise RuntimeError(
                "Gmail refused the login. Use a 16-character app password "
                "(myaccount.google.com/apppasswords, needs 2-Step Verification), not your normal password. "
                f"Gmail said: {exc}") from None
        typ, data = self.imap.list()
        for raw in data or []:
            line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
            m = re.match(r'\((?P<flags>[^)]*)\)\s+"(?P<sep>[^"]*)"\s+(?P<name>.+)$', line)
            if not m:
                continue
            name = m.group("name").strip()
            flags = m.group("flags")
            for key, flag in (("drafts", "\\Drafts"), ("sent", "\\Sent"), ("all", "\\All")):
                if flag in flags:
                    self.folders[key] = name
            self._labels.add(name.strip('"'))
        missing = [k for k in ("drafts", "sent", "all") if k not in self.folders]
        if missing:
            raise RuntimeError(f"Gmail did not list its {', '.join(missing)} folder. In Gmail: Settings > "
                               "Forwarding and POP/IMAP > Folder size limits and Labels: make sure Drafts, "
                               "Sent Mail and All Mail have 'Show in IMAP' ticked.")
        return self

    def close(self) -> None:
        try:
            self.imap.logout()
        except Exception:
            pass
        self.imap = None

    def __enter__(self):
        return self.connect()

    def __exit__(self, *a):
        self.close()

    # ------------------------------------------------------------ labels

    def ensure_label(self, name: str) -> None:
        root = name.split("/")[0]
        for lab in ([root] if root != name else []) + [name]:
            if mutf7(lab) in self._labels:
                continue
            self.imap.create(_q(lab))          # "already exists" is fine
            self._labels.add(mutf7(lab))

    def _uids(self, data) -> list[str]:
        raw = (data[0] or b"") if data else b""
        return (raw.decode() if isinstance(raw, bytes) else str(raw)).split()

    def search(self, query: str) -> list[str]:
        """Gmail search syntax over All Mail. Returns UIDs, oldest first."""
        self.imap.select(self.folders["all"], readonly=True)
        q = '"' + query.replace("\\", "\\\\").replace('"', '\\"') + '"'
        typ, data = self.imap.uid("SEARCH", "X-GM-RAW", q)
        return self._uids(data) if typ == "OK" else []

    def add_label(self, uids: list[str], name: str) -> None:
        """Label messages found with search() (All Mail UIDs)."""
        if not uids:
            return
        self.ensure_label(name)
        self.imap.select(self.folders["all"])
        self.imap.uid("STORE", ",".join(uids), "+X-GM-LABELS", f"({_q(name)})")

    def move_label(self, old: str, new: str) -> int:
        """Everything under label `old` gets label `new` instead; `old` is removed."""
        if mutf7(old) not in self._labels:
            return 0
        self.ensure_label(new)
        typ, _ = self.imap.select(_q(old))
        if typ != "OK":
            return 0
        typ, data = self.imap.uid("SEARCH", "ALL")
        uids = self._uids(data)
        if uids:
            ids = ",".join(uids)
            self.imap.uid("COPY", ids, _q(new))                  # in Gmail, copy = add the label
            self.imap.uid("STORE", ids, "+FLAGS", "(\\Deleted)")  # in a label folder, delete = remove the label
            self.imap.expunge()
        self.imap.close()
        self.imap.delete(_q(old))
        self._labels.discard(mutf7(old))
        return len(uids)

    # ----------------------------------------------------------- message

    def build(self, to: str, subject: str, text: str, html_body: str,
              attachment: Path | None = None, picture: Path | None = None) -> EmailMessage:
        msg = EmailMessage()
        msg["From"] = self.address
        msg["To"] = to
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain=self.address.split("@")[-1])
        msg.set_content(text)
        msg.add_alternative(html_body, subtype="html")
        if picture and picture.is_file():
            msg.get_payload()[1].add_related(picture.read_bytes(), "image", "jpeg", cid="<sig>", filename="signature.jpg")
        if attachment and attachment.is_file():
            msg.add_attachment(attachment.read_bytes(), maintype="application", subtype="pdf", filename=attachment.name)
        return msg

    # -------------------------------------------------------------- send

    def send(self, to: str, subject: str, text: str, html_body: str,
             attachment: Path | None = None, picture: Path | None = None, smtp_factory=None) -> str:
        """Send one email from the user's Gmail (SMTP, same app password).
        Gmail keeps its own copy in Sent. Only ever called for rows the
        person ticked and confirmed in the app."""
        import smtplib
        msg = self.build(to, subject, text, html_body, attachment, picture)
        make = smtp_factory or (lambda: smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60))
        with make() as smtp:
            try:
                smtp.login(self.address, self.password)
            except smtplib.SMTPAuthenticationError as exc:
                raise RuntimeError("Gmail refused the login for sending. Check the app password in Setup. "
                                   f"Gmail said: {exc.smtp_error!r}") from None
            smtp.send_message(msg)
        return msg["Message-ID"]

    # ------------------------------------------------------------ drafts

    def create_draft(self, to: str, subject: str, text: str, html_body: str,
                     attachment: Path | None = None, picture: Path | None = None,
                     label: str = "") -> str:
        msg = self.build(to, subject, text, html_body, attachment, picture)
        typ, data = self.imap.append(self.folders["drafts"], "(\\Draft)", imaplib.Time2Internaldate(time.time()),
                                     msg.as_bytes())
        if typ != "OK":
            raise RuntimeError(f"Gmail did not accept the draft: {data}")
        if label:
            self.ensure_label(label)
            m = re.search(rb"APPENDUID \d+ (\d+)", b" ".join(d for d in data if isinstance(d, bytes)))
            self.imap.select(self.folders["drafts"])
            uid = m.group(1).decode() if m else ""
            if not uid:
                typ, found = self.imap.uid("SEARCH", "HEADER", "Message-ID", f'"{msg["Message-ID"]}"')
                uid = (self._uids(found) or [""])[-1]
            if uid:
                self.imap.uid("STORE", uid, "+X-GM-LABELS", f"({_q(label)})")
        return msg["Message-ID"]

    # ------------------------------------------------------------ reading

    def headers(self, uids: list[str]) -> list[dict]:
        """From, subject, date and the first part of the text of messages
        found with search()."""
        out = []
        if not uids:
            return out
        self.imap.select(self.folders["all"], readonly=True)
        import email
        from email.header import decode_header, make_header
        for uid in uids[-15:]:
            typ, data = self.imap.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)] BODY.PEEK[TEXT]<0.4000>)")
            if typ != "OK":
                continue
            head, text = b"", b""
            for part in data:
                if isinstance(part, tuple):
                    if b"HEADER" in part[0]:
                        head = part[1]
                    else:
                        text = part[1]
            h = email.message_from_bytes(head)

            def dec(v):
                try:
                    return str(make_header(decode_header(v or "")))
                except Exception:
                    return v or ""
            body = text.decode("utf-8", "replace")
            body = re.sub(r"=\r?\n", "", body)
            body = re.sub(r"<[^>]+>", " ", body)
            out.append({"uid": uid, "from": dec(h.get("From")), "subject": dec(h.get("Subject")),
                        "date": h.get("Date", ""), "text": " ".join(body.split())[:1500]})
        return out


def today() -> str:
    return date.today().isoformat()
