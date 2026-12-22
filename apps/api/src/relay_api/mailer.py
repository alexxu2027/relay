"""Email, behind one small door. RELAY_MAIL picks what's behind it:

- off (default): Relay sends nothing. Password resets go through `relay-admin reset-link`.
- file: each message is written to RELAY_MAIL_DIR. A stand-in for development and tests.
- smtp: a real mail service.

Sending happens on one background thread, so a page never waits for a mail server and never
takes longer for an address that has an account than for one that doesn't.
"""

from __future__ import annotations

import logging
import queue
import smtplib
import ssl
import threading
import uuid
from email.message import EmailMessage
from pathlib import Path

log = logging.getLogger("relay.mail")
MAX_WAITING = 200


class Mailer:
    def __init__(self, settings):
        self.s = settings
        self.on = settings.mail != "off"
        self.jobs: queue.Queue = queue.Queue(MAX_WAITING)
        self.thread: threading.Thread | None = None
        self.lock = threading.Lock()

    def run(self, job) -> None:
        """Do some work that ends in an email, without making the visitor wait."""
        if self.s.mail == "file":
            return self._safely(job)  # at once, so development and tests can look right away
        with self.lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self._loop, name="relay-mail", daemon=True)
                self.thread.start()
        try:
            self.jobs.put_nowait(job)
        except queue.Full:
            log.error("mail queue is full; a message was dropped")

    def send(self, to: str, subject: str, body: str) -> None:
        if self.on:
            self.run(lambda: self.deliver(to, subject, body))

    def _loop(self) -> None:
        while True:
            self._safely(self.jobs.get())

    def _safely(self, job) -> None:
        try:
            job()
        except Exception as exc:  # never the address or the text: both are private
            log.error("could not send an email: %s", type(exc).__name__)

    def deliver(self, to: str, subject: str, body: str) -> None:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.s.mail_from, to, subject
        msg.set_content(body)
        if self.s.mail == "file":
            folder = Path(self.s.mail_dir)
            folder.mkdir(parents=True, exist_ok=True)
            n = len(list(folder.glob("*.txt")))
            (folder / f"{n:04d}-{uuid.uuid4().hex[:6]}.txt").write_text(f"To: {to}\nSubject: {subject}\n\n{body}", encoding="utf-8")
            return
        tls = ssl.create_default_context()
        if self.s.smtp_port == 465:
            server = smtplib.SMTP_SSL(self.s.smtp_host, self.s.smtp_port, timeout=20, context=tls)
        else:
            server = smtplib.SMTP(self.s.smtp_host, self.s.smtp_port, timeout=20)
        with server:
            if self.s.smtp_port != 465:
                server.starttls(context=tls)  # refuses to go on without encryption
            if self.s.smtp_user:
                server.login(self.s.smtp_user, self.s.smtp_password)
            server.send_message(msg)
